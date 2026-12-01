"""Earnings dates, against a pretend Finnhub. No network and no key."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import requests
from pydantic import SecretStr

from trader.data.company import CompanyDataError
from trader.data.finnhub import LOOK_AHEAD_DAYS, TIMEOUT_SECONDS, Finnhub

NOW = datetime(2026, 11, 26, 2, tzinfo=UTC)  # still November 25 in New York


def row(when="2027-01-27", symbol="AAPL", **changes):
    return {"date": when, "symbol": symbol, "epsEstimate": 2.9588, "hour": "amc", **changes}


class Session:
    def __init__(self, rows=None, status=200, body=None, error=None):
        self.rows, self.status, self.body, self.error = rows, status, body, error
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, params, timeout))
        if self.error:
            raise self.error
        body = self.body if self.body is not None else {"earningsCalendar": self.rows or []}

        class Answer:
            status_code = self.status

            @staticmethod
            def json():
                if isinstance(body, Exception):
                    raise body
                return body

        return Answer()


def facts(session):
    return Finnhub(session, now=lambda: NOW).facts("AAPL")


def test_the_next_date_is_the_earliest_one():
    f = facts(Session([row("2027-04-29"), row("2027-01-27"), row("2027-02-01")]))
    assert f.next_earnings == date(2027, 1, 27)
    assert f.earnings_time == "amc"
    assert f.eps_estimate == Decimal("2.9588")


def test_no_rows_means_not_known():
    f = facts(Session([]))
    assert f.next_earnings is None
    assert f.eps_estimate is None


def test_a_blank_time_and_missing_estimate_are_not_known():
    f = facts(Session([row(hour="", epsEstimate=None)]))
    assert f.next_earnings is not None
    assert f.earnings_time is None
    assert f.eps_estimate is None


@pytest.mark.parametrize("bad", ["n/a", float("nan"), float("inf")])
def test_a_nonsense_estimate_is_not_a_number(bad):
    assert facts(Session([row(epsEstimate=bad)])).eps_estimate is None


def test_a_negative_estimate_is_kept():
    assert facts(Session([row(epsEstimate=-2.3297)])).eps_estimate == Decimal("-2.3297")


def test_it_asks_about_the_right_company_and_days_in_new_york_time():
    s = Session([row()])
    facts(s)
    ((_, params, timeout),) = s.calls
    assert params == {"from": "2026-11-25", "to": "2027-03-25", "symbol": "AAPL"}
    assert (date(2027, 3, 25) - date(2026, 11, 25)).days == LOOK_AHEAD_DAYS
    assert timeout == TIMEOUT_SECONDS


def test_the_key_is_in_a_header_not_the_address():
    session = Finnhub.connect(SecretStr("made-up"))._session
    assert session.headers["X-Finnhub-Token"] == "made-up"


def test_the_answer_is_remembered():
    s = Session([row()])
    f = Finnhub(s, now=lambda: NOW)
    assert f.facts("AAPL") is f.facts("AAPL")
    assert len(s.calls) == 1


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_a_refusal_is_an_error_with_no_key_in_it(status):
    with pytest.raises(CompanyDataError, match=f"HTTP {status}"):
        facts(Session(status=status))


@pytest.mark.parametrize(
    "error", [requests.ConnectionError("token=KEY-123"), requests.Timeout("KEY-123")]
)
def test_a_network_problem_is_an_error_without_details(error):
    with pytest.raises(CompanyDataError) as e:
        facts(Session(error=error))
    assert "KEY-123" not in str(e.value)


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"earningsCalendar": None},
        {"earningsCalendar": [{"date": "soon", "symbol": "AAPL"}]},
        {"earningsCalendar": [{"symbol": "AAPL"}]},
        {"earningsCalendar": [row(symbol="MSFT")]},
        {"earningsCalendar": [row("2026-11-24")]},  # already past
        ValueError("not json"),
    ],
)
def test_a_strange_answer_is_an_error_not_a_guess(body):
    with pytest.raises(CompanyDataError):
        facts(Session(body=body))


def test_an_error_is_not_remembered():
    s = Session(status=500)
    f = Finnhub(s, now=lambda: NOW)
    for _ in range(2):
        with pytest.raises(CompanyDataError):
            f.facts("AAPL")
    s.status, s.rows = 200, [row()]
    assert f.facts("AAPL").next_earnings == date(2027, 1, 27)


# --- company figures --------------------------------------------------------------------

PROFILE = {"ticker": "AAPL", "name": "Apple Inc.", "finnhubIndustry": "Technology",
           "marketCapitalization": 5144392.42}  # fmt: skip
METRIC = {"metric": {"peTTM": 38.8859, "psTTM": 10.7339, "epsTTM": 8.9745,
                     "revenueGrowthTTMYoy": 15.06, "epsGrowthTTMYoy": 20.31,
                     "grossMarginTTM": 48.79, "operatingMarginTTM": 33.01,
                     "netProfitMarginTTM": 27.6, "totalDebt/totalEquityQuarterly": 0.7147,
                     "beta": 1.0644, "52WeekHigh": 360.83, "52WeekLow": 243.42,
                     "dividendYieldIndicatedAnnual": 0.505}}  # fmt: skip
EARNINGS = [
    {
        "symbol": "AAPL",
        "estimate": 1.9271,
        "actual": 1.91,
        "period": "2026-06-30",
        "year": 2026,
        "quarter": 3,
    },
    {
        "symbol": "AAPL",
        "estimate": 2.0263,
        "actual": 2.1,
        "period": "2026-09-30",
        "year": 2026,
        "quarter": 4,
    },
]
RATINGS = [
    {"symbol": "AAPL", "period": "2026-10-01", "strongBuy": 11, "buy": 20, "hold": 14,
     "sell": 3, "strongSell": 1},
    {"symbol": "AAPL", "period": "2026-11-01", "strongBuy": 11, "buy": 19, "hold": 15,
     "sell": 3, "strongSell": 1},
]  # fmt: skip


class Routes:
    """A pretend Finnhub that answers each address with its own body."""

    def __init__(self, **changes):
        self.bodies = {
            "profile2": PROFILE, "metric": METRIC, "earnings": EARNINGS,
            "recommendation": RATINGS, **changes,
        }  # fmt: skip
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, params, timeout))
        body = self.bodies[url.rsplit("/", 1)[-1]]

        class Answer:
            status_code = 200

            @staticmethod
            def json():
                return body

        return Answer()


def figures(session):
    return Finnhub(session, now=lambda: NOW).fundamentals("AAPL")


def test_company_figures_are_read():
    f = figures(Routes())
    assert (f.name, f.industry) == ("Apple Inc.", "Technology")
    assert f.pe == Decimal("38.8859")
    assert f.debt_to_equity == Decimal("0.7147")
    assert f.high_52w == Decimal("360.83")
    assert [q.name for q in f.surprises] == ["fiscal Q4 2026", "fiscal Q3 2026"]
    assert round(f.surprises[0].surprise_pct, 2) == Decimal("3.64")
    assert f.analysts.month == date(2026, 11, 1)  # the latest month
    assert f.analysts.buy == 19


def test_missing_figures_are_not_known():
    f = figures(Routes(profile2={}, metric={"metric": {}}, earnings=[], recommendation=[]))
    assert f.name is None and f.pe is None and f.beta is None
    assert f.surprises == () and f.analysts is None


def test_a_missing_estimate_has_no_surprise():
    f = figures(Routes(earnings=[{"symbol": "AAPL", "estimate": None, "actual": 2.1,
                                  "period": "2026-09-30"}]))  # fmt: skip
    assert f.surprises[0].surprise_pct is None
    assert f.surprises[0].name == "period labelled 2026-09-30"  # no fiscal numbering given


@pytest.mark.parametrize(
    "changes",
    [
        {"profile2": {**PROFILE, "ticker": "MSFT"}},
        {"earnings": [{**EARNINGS[0], "symbol": "MSFT"}]},
        {"recommendation": [{**RATINGS[1], "symbol": "MSFT"}]},
        {"earnings": [{**EARNINGS[0], "period": "soon"}]},
    ],
)
def test_an_answer_about_another_company_or_garbled_is_refused(changes):
    with pytest.raises(CompanyDataError):
        figures(Routes(**changes))


def test_company_figures_send_the_key_only_in_the_header():
    s = Routes()
    figures(s)
    assert len(s.calls) == 4
    assert all("token" not in str(params).lower() for _, params, _ in s.calls)
    assert all(timeout == TIMEOUT_SECONDS for _, _, timeout in s.calls)
