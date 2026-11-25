"""Company facts the broker doesn't give us. Providers plug in here.

No provider is set up yet (the owner chooses one in Phase 2), so every answer is "unknown",
and unknown never counts as passing.
"""

from datetime import date
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class CompanyFacts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    symbol: str
    category: str | None = None  # a name from universe.yaml, or None if not known
    next_earnings: date | None = None
    eps_estimate: Decimal | None = None


class CompanyData(Protocol):
    def facts(self, symbol: str) -> CompanyFacts: ...


class NoProvider:
    """Used until the owner chooses a provider."""

    def facts(self, symbol: str) -> CompanyFacts:
        return CompanyFacts(symbol=symbol)
