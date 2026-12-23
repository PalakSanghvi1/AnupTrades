"""Absolute ceilings for the risk limits.

`config/risk_limits.yaml` can make a limit stricter than these, never looser. They are
set to the owner's starting values, so loosening a limit takes a deliberate change here
as well as in the config file.
"""

import math
from collections.abc import Mapping
from types import MappingProxyType

# The config value may not be higher than this.
AT_MOST: Mapping[str, float] = MappingProxyType(
    {
        "account.max_drawdown_halt_pct": 10,
        "account.max_drawdown_halt_usd": 150,
        "account.daily_loss_halt_pct": 3,
        "account.daily_loss_halt_usd": 75,
        "account.weekly_loss_halt_pct": 6,
        "account.weekly_loss_halt_usd": 150,
        "per_trade.max_loss_pct": 4,  # raised from 2 by the owner, 2026-11-25
        "per_trade.max_loss_usd": 100,
        "portfolio.max_open_positions": 5,
        "portfolio.max_total_risk_pct": 20,
        "portfolio.max_per_ticker_exposure_pct": 30,
        "portfolio.max_new_entries_per_day": 3,
        "orders.max_quote_age_seconds": 60,
        "liquidity.max_spread_pct_of_mid": 10,
    }
)

# The config value may not be lower than this.
AT_LEAST: Mapping[str, float] = MappingProxyType(
    {
        "liquidity.min_open_interest": 500,
        "liquidity.min_option_volume": 100,
        "liquidity.min_underlying_avg_volume": 1_000_000,
        "timing.close_before_expiry_days": 1,
    }
)

# These must always be forbidden, whatever the config says.
ALWAYS_FORBIDDEN: frozenset[str] = frozenset(
    {
        "naked_call",
        "uncovered_put",
        "short_stock",
        "any_position_with_undefined_max_loss",
        "borrowing_on_margin",
    }
)

# The only order types allowed for options. Market orders are never allowed.
OPTION_ORDER_TYPES: frozenset[str] = frozenset({"limit"})

# Halts during which a close that only reduces risk may still be sent (owner, 2026-11-25).
# Every other halt, and any halt we can't read, blocks everything.
CLOSES_ALLOWED_DURING: frozenset[str] = frozenset({"drawdown"})

# The owner's longest hold (2026-11-25).
MAX_HOLD_TRADING_DAYS = 10

# Earnings dates are estimates, so stay this many calendar days clear of them. A date that
# isn't a trading day is a poor estimate and gets a wider margin.
EARNINGS_MARGIN_DAYS = 5
UNRELIABLE_EARNINGS_MARGIN_DAYS = 14

# A sold call can be assigned the day before its stock's ex-dividend date. Stay this many
# calendar days clear after the planned exit, in case the exit runs late.
DIVIDEND_MARGIN_DAYS = 5

# How far a limit price may be from the market, on the side that gives money away.
MAX_LIMIT_FROM_MARKET_PCT = 10

# Live trading isn't built. Phase 9 changes this, after Gate A and only with the owner.
LIVE_TRADING_ENABLED = False


def violation(key: str, value: float) -> str | None:
    """Return a plain-language reason if `value` breaks the ceiling for `key`, else None.

    Raises KeyError for a limit that has no ceiling, so a new limit can't be added
    without deciding on one.
    """
    if key not in AT_MOST and key not in AT_LEAST:
        raise KeyError(f"no ceiling defined for {key}")
    if not math.isfinite(value):
        return f"{key} is {value}, which is not a real number"
    if key in AT_MOST and value > AT_MOST[key]:
        return f"{key} is {value}, above the ceiling of {AT_MOST[key]} set in code"
    if key in AT_LEAST and value < AT_LEAST[key]:
        return f"{key} is {value}, below the floor of {AT_LEAST[key]} set in code"
    return None
