"""Which stocks and options pass the owner's universe rules and the liquidity limits.

Passing the screen only means something is worth researching. The risk engine (Phase 3)
checks every proposal again.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from trader.brokers.base import Broker, BrokerError
from trader.config import Config, LiquidityLimits, Universe
from trader.data.company import CompanyData, CompanyDataError
from trader.models import Contract

NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class ScreenResult:
    symbol: str
    problem: str | None  # None means it passed
    average_volume: int | None = None
    contracts: int = 0
    liquid_contracts: int = 0
    next_earnings: date | None = None
    earnings_time: str | None = None


def universe_problem(symbol: str, universe: Universe) -> str | None:
    """Why the owner's rules exclude this stock, or None if they allow it."""
    if symbol in universe.deny_tickers:
        return "excluded by name in universe.yaml"
    if universe.sector_of(symbol) is None:
        return "not on the owner's list in universe.yaml"
    return None


def contract_problems(c: Contract, limits: LiquidityLimits) -> list[str]:
    """Every liquidity limit this option misses. Anything unknown is a miss."""
    problems = []
    if c.open_interest is None or c.open_interest < limits.min_open_interest:
        problems.append("open interest")
    if c.volume is None or c.volume < limits.min_option_volume:
        problems.append("volume")
    spread = c.quote.spread_pct if c.quote else None
    if spread is None or spread > limits.max_spread_pct_of_mid:
        problems.append("price gap")
    return problems


def expiry_window(config: Config, today: date) -> tuple[date, date]:
    low, high = config.risk.timing.entry_dte_range
    return today + timedelta(days=low), today + timedelta(days=high)


def screen(
    symbols: Sequence[str], broker: Broker, companies: CompanyData, config: Config, now: datetime
) -> list[ScreenResult]:
    return [_screen_one(s, broker, companies, config, now) for s in symbols]


def _screen_one(
    symbol: str, broker: Broker, companies: CompanyData, config: Config, now: datetime
) -> ScreenResult:
    limits = config.risk.liquidity
    problem = universe_problem(symbol, config.universe)
    if problem:
        return ScreenResult(symbol, problem)
    try:
        volume = broker.average_volume(symbol)
        if volume < limits.min_underlying_avg_volume:
            return ScreenResult(symbol, "the stock trades too few shares a day", volume)
        today = now.astimezone(NEW_YORK).date()
        chain = broker.chain(symbol, *expiry_window(config, today))
        liquid = sum(not contract_problems(c, limits) for c in chain)
        found: dict[str, Any] = {
            "average_volume": volume,
            "contracts": len(chain),
            "liquid_contracts": liquid,
        }
        if not liquid:
            return ScreenResult(symbol, "no option passes the liquidity limits", **found)
        # Asked last, because free calls are limited.
        facts = companies.facts(symbol)
    except (BrokerError, CompanyDataError) as e:
        return ScreenResult(symbol, f"couldn't check: {e}")
    if facts.next_earnings is None:
        return ScreenResult(symbol, "the next earnings date isn't known", **found)
    return ScreenResult(
        symbol,
        None,
        **found,
        next_earnings=facts.next_earnings,
        earnings_time=facts.earnings_time,
    )
