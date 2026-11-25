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


class CompanyData(Protocol):
    def facts(self, symbol: str) -> CompanyFacts: ...
