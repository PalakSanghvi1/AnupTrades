from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from trader.brokers.base import BrokerError
from trader.config import load_config
from trader.data.company import CompanyFacts, NoProvider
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
        symbol="X", underlying="SPY", type="call", strike=D(50), expiry=date(2026, 12, 18),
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


class Facts:
    def __init__(self, category):
        self.category = category

    def facts(self, symbol):
        return CompanyFacts(symbol=symbol, category=self.category)


# --- the owner's universe ---------------------------------------------------------------


@pytest.mark.parametrize("symbol", CONFIG.universe.allow_tickers)
def test_named_exceptions_are_allowed(symbol):
    assert universe_problem(symbol, CONFIG.universe, None) is None


@pytest.mark.parametrize("symbol", CONFIG.universe.deny_tickers)
def test_named_exclusions_lose_even_with_a_good_category(symbol):
    assert universe_problem(symbol, CONFIG.universe, "other")


@pytest.mark.parametrize("category", CONFIG.universe.deny_categories)
def test_denied_categories(category):
    assert category in universe_problem("ABC", CONFIG.universe, category)


@pytest.mark.parametrize("category", [*CONFIG.universe.allow_categories, "other"])
def test_allowed_categories(category):
    assert universe_problem("ABC", CONFIG.universe, category) is None


@pytest.mark.parametrize("category", [None, "", "something_new"])
def test_unknown_companies_are_excluded(category):
    assert universe_problem("ABC", CONFIG.universe, category)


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


def run(broker, symbol="SPY", companies=None):
    return screen([symbol], broker, companies or NoProvider(), CONFIG, NOW)[0]


def test_a_good_stock_passes():
    r = run(FakeBroker(chain=[contract(), contract(volume=0)]))
    assert r.problem is None
    assert (r.contracts, r.liquid_contracts) == (2, 1)


def test_it_only_looks_at_the_owners_expiry_range():
    b = FakeBroker()
    run(b)
    assert b.window == (date(2026, 12, 16), date(2027, 1, 9))
    assert expiry_window(CONFIG, NOW.date()) == b.window


def test_excluded_stocks_are_never_looked_up():
    b = FakeBroker()
    assert run(b, "KR").problem
    assert run(b, "AAPL").problem.startswith("not reviewed")
    assert b.asked == []


def test_a_reviewed_stock_is_looked_up():
    assert run(FakeBroker(), "AAPL", Facts("other")).problem is None


def test_a_thin_stock_fails():
    assert "too few shares" in run(FakeBroker(volume=999_999)).problem


def test_no_liquid_options_fails():
    assert "no option passes" in run(FakeBroker(chain=[contract(volume=0)])).problem


def test_a_broker_problem_fails_that_stock():
    class Broken(FakeBroker):
        def chain(self, *_):
            raise BrokerError("down")

    assert run(Broken()).problem == "couldn't check: down"
