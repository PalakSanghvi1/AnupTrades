"""Earnings dates from Finnhub Free. The key travels in a header, never in the address."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import requests
from pydantic import SecretStr

from trader.data.company import CompanyDataError, CompanyFacts

URL = "https://finnhub.io/api/v1/calendar/earnings"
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

    def _read(self, symbol: str) -> CompanyFacts:
        today = self._now().astimezone(NEW_YORK).date()
        params = {
            "from": today.isoformat(),
            "to": (today + timedelta(days=LOOK_AHEAD_DAYS)).isoformat(),
            "symbol": symbol,
        }
        try:
            answer = self._session.get(URL, params=params, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as e:
            raise CompanyDataError(
                f"couldn't reach Finnhub for {symbol} ({type(e).__name__})"
            ) from None
        if answer.status_code != 200:
            raise CompanyDataError(f"Finnhub refused {symbol} (HTTP {answer.status_code})")
        try:
            return self._parse(symbol, today, answer.json())
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as e:
            raise CompanyDataError(
                f"Finnhub's answer for {symbol} didn't make sense ({type(e).__name__})"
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
