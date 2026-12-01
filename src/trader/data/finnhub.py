"""Earnings dates and company figures from Finnhub Free. The key travels in a header, never
in the address."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import requests
from pydantic import SecretStr

from trader.data.company import Analysts, CompanyDataError, CompanyFacts, Fundamentals, Surprise

BASE = "https://finnhub.io/api/v1"
URL = f"{BASE}/calendar/earnings"
# Finnhub's name for each figure in /stock/metric.
MEASURES = {
    "pe": "peTTM",
    "price_to_sales": "psTTM",
    "eps": "epsTTM",
    "sales_growth_pct": "revenueGrowthTTMYoy",
    "eps_growth_pct": "epsGrowthTTMYoy",
    "gross_margin_pct": "grossMarginTTM",
    "operating_margin_pct": "operatingMarginTTM",
    "net_margin_pct": "netProfitMarginTTM",
    "debt_to_equity": "totalDebt/totalEquityQuarterly",
    "beta": "beta",
    "high_52w": "52WeekHigh",
    "low_52w": "52WeekLow",
    "dividend_yield_pct": "dividendYieldIndicatedAnnual",
}
NEW_YORK = ZoneInfo("America/New_York")
TIMEOUT_SECONDS = 20
# Companies report about every 13 weeks, so a listed company with nothing in this window
# means we don't know its date.
LOOK_AHEAD_DAYS = 120


class Finnhub:
    def __init__(
        self, session: requests.Session, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._session, self._now = session, now
        self._cache: dict[str, CompanyFacts] = {}

    @classmethod
    def connect(cls, key: SecretStr) -> "Finnhub":
        session = requests.Session()
        session.headers["X-Finnhub-Token"] = key.get_secret_value()
        return cls(session)

    def facts(self, symbol: str) -> CompanyFacts:
        if symbol not in self._cache:
            self._cache[symbol] = self._read(symbol)
        return self._cache[symbol]

    def _get(self, url: str, symbol: str, params: dict[str, str]) -> Any:
        try:
            answer = self._session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as e:
            raise CompanyDataError(
                f"couldn't reach Finnhub for {symbol} ({type(e).__name__})"
            ) from None
        if answer.status_code != 200:
            raise CompanyDataError(f"Finnhub refused {symbol} (HTTP {answer.status_code})")
        try:
            return answer.json()
        except ValueError:
            raise CompanyDataError(f"Finnhub's answer for {symbol} wasn't readable") from None

    def _read(self, symbol: str) -> CompanyFacts:
        today = self._now().astimezone(NEW_YORK).date()
        params = {
            "from": today.isoformat(),
            "to": (today + timedelta(days=LOOK_AHEAD_DAYS)).isoformat(),
            "symbol": symbol,
        }
        data = self._get(URL, symbol, params)
        try:
            return self._parse(symbol, today, data)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as e:
            raise CompanyDataError(
                f"Finnhub's answer for {symbol} didn't make sense ({type(e).__name__})"
            ) from None

    def fundamentals(self, symbol: str) -> Fundamentals:
        """Profile, key figures, the last four quarters' surprises and analyst ratings."""
        profile = self._get(f"{BASE}/stock/profile2", symbol, {"symbol": symbol})
        metric = self._get(f"{BASE}/stock/metric", symbol, {"symbol": symbol, "metric": "all"})
        earnings = self._get(f"{BASE}/stock/earnings", symbol, {"symbol": symbol})
        ratings = self._get(f"{BASE}/stock/recommendation", symbol, {"symbol": symbol})
        try:
            return _fundamentals(symbol, profile, metric, earnings, ratings)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as e:
            raise CompanyDataError(
                f"Finnhub's figures for {symbol} didn't make sense ({type(e).__name__})"
            ) from None

    @staticmethod
    def _parse(symbol: str, today: date, data: Any) -> CompanyFacts:
        rows = []
        for row in data["earningsCalendar"]:
            when = date.fromisoformat(row["date"])
            if row["symbol"] != symbol or when < today:
                raise ValueError("a row for another company or a past date")
            rows.append((when, row))
        if not rows:
            return CompanyFacts(symbol=symbol)
        when, row = min(rows, key=lambda r: r[0])
        estimate = row.get("epsEstimate")
        return CompanyFacts(
            symbol=symbol,
            next_earnings=when,
            earnings_time=row.get("hour") or None,
            eps_estimate=_estimate(estimate),
        )


def _estimate(value: Any) -> Decimal | None:
    """The analyst estimate, or None if it isn't a real number."""
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _fundamentals(symbol: str, profile: Any, metric: Any, earnings: Any,
                  ratings: Any) -> Fundamentals:  # fmt: skip
    if profile and profile.get("ticker") not in (None, symbol):
        raise ValueError("a profile for another company")
    figures = metric.get("metric") or {}
    surprises = []
    for row in earnings:
        if row.get("symbol") not in (None, symbol):
            raise ValueError("earnings for another company")
        surprises.append(
            Surprise(
                label=date.fromisoformat(row["period"]),
                fiscal_year=_whole(row.get("year")),
                fiscal_quarter=_whole(row.get("quarter")),
                expected=_estimate(row.get("estimate")),
                actual=_estimate(row.get("actual")),
            )
        )
    latest = max(ratings, key=lambda r: r["period"]) if ratings else None
    if latest is not None and latest.get("symbol") not in (None, symbol):
        raise ValueError("ratings for another company")
    return Fundamentals(
        symbol=symbol,
        name=_text(profile.get("name")),
        industry=_text(profile.get("finnhubIndustry")),
        market_cap_musd=_estimate(profile.get("marketCapitalization")),
        **{field: _estimate(figures.get(name)) for field, name in MEASURES.items()},
        surprises=tuple(sorted(surprises, key=lambda x: x.label, reverse=True)),
        analysts=None if latest is None else Analysts(
            month=date.fromisoformat(latest["period"]),
            strong_buy=int(latest["strongBuy"]),
            buy=int(latest["buy"]),
            hold=int(latest["hold"]),
            sell=int(latest["sell"]),
            strong_sell=int(latest["strongSell"]),
        ),
    )  # fmt: skip
