"""Company facts the broker doesn't give us. Providers plug in here."""

from datetime import date
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class CompanyDataError(Exception):
    """The provider's answer is missing or can't be trusted."""


class CompanyFacts(BaseModel):
    """None always means "not known", never "doesn't happen"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    symbol: str
    next_earnings: date | None = None
    earnings_time: str | None = None  # bmo = before the open, amc = after the close
    eps_estimate: Decimal | None = None


class Surprise(BaseModel):
    """One quarter's earnings per share: what analysts expected and what came in."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Finnhub's label for the quarter, used only for order. It isn't always the real end
    # date: NVIDIA's quarter that ended in October 2026 is labelled 2026-12-31.
    label: date
    fiscal_year: int | None = None  # the company's own numbering
    fiscal_quarter: int | None = None
    expected: Decimal | None = None
    actual: Decimal | None = None

    @property
    def name(self) -> str:
        if self.fiscal_year and self.fiscal_quarter:
            return f"fiscal Q{self.fiscal_quarter} {self.fiscal_year}"
        return f"period labelled {self.label}"

    @property
    def surprise_pct(self) -> Decimal | None:
        if self.expected is None or self.actual is None or self.expected == 0:
            return None
        return (self.actual - self.expected) / abs(self.expected) * 100


class Analysts(BaseModel):
    """How many analysts rate the stock each way, for one month."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    month: date
    strong_buy: int
    buy: int
    hold: int
    sell: int
    strong_sell: int


class Fundamentals(BaseModel):
    """Company figures for research. None always means "not known". Percentages are in
    percent (15.1 means 15.1%); growth compares the last 12 months with the 12 before."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    symbol: str
    name: str | None = None
    industry: str | None = None
    market_cap_musd: Decimal | None = None  # millions of dollars
    pe: Decimal | None = None  # price / last 12 months' earnings per share
    price_to_sales: Decimal | None = None
    eps: Decimal | None = None  # last 12 months
    sales_growth_pct: Decimal | None = None
    eps_growth_pct: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    operating_margin_pct: Decimal | None = None
    net_margin_pct: Decimal | None = None
    debt_to_equity: Decimal | None = None
    beta: Decimal | None = None
    high_52w: Decimal | None = None
    low_52w: Decimal | None = None
    dividend_yield_pct: Decimal | None = None
    surprises: tuple[Surprise, ...] = ()  # newest first
    analysts: Analysts | None = None  # the latest month


class CompanyData(Protocol):
    def facts(self, symbol: str) -> CompanyFacts: ...


class CompanyResearch(CompanyData, Protocol):
    def fundamentals(self, symbol: str) -> Fundamentals: ...
