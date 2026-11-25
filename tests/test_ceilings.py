"""Ceilings live in code, so a bad config value can't remove a limit."""

import math

import pytest

from trader.risk import ceilings

AT_MOST = sorted(ceilings.AT_MOST.items())
AT_LEAST = sorted(ceilings.AT_LEAST.items())


@pytest.mark.parametrize(("key", "limit"), AT_MOST)
def test_value_at_the_ceiling_passes(key, limit):
    assert ceilings.violation(key, limit) is None


@pytest.mark.parametrize(("key", "limit"), AT_MOST)
def test_value_above_the_ceiling_fails(key, limit):
    assert key in ceilings.violation(key, limit * 1.01)


@pytest.mark.parametrize(("key", "limit"), AT_LEAST)
def test_value_at_the_floor_passes(key, limit):
    assert ceilings.violation(key, limit) is None


@pytest.mark.parametrize(("key", "limit"), AT_LEAST)
def test_value_below_the_floor_fails(key, limit):
    assert key in ceilings.violation(key, limit * 0.99)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("key", ["per_trade.max_loss_pct", "liquidity.min_open_interest"])
def test_not_a_real_number_fails(key, bad):
    assert ceilings.violation(key, bad) is not None


def test_stricter_values_pass():
    assert ceilings.violation("per_trade.max_loss_pct", 1) is None
    assert ceilings.violation("liquidity.min_open_interest", 5000) is None


def test_a_numeric_limit_nobody_gave_a_ceiling_is_an_error():
    with pytest.raises(KeyError):
        ceilings.violation("per_trade.something_new", 1)


def test_ceilings_cannot_be_changed_at_runtime():
    with pytest.raises(TypeError):
        ceilings.AT_MOST["per_trade.max_loss_pct"] = 100


def test_fixed_safety_margins():
    assert ceilings.MAX_HOLD_TRADING_DAYS == 10
    assert ceilings.EARNINGS_MARGIN_DAYS == 5
    assert ceilings.UNRELIABLE_EARNINGS_MARGIN_DAYS == 14
    assert ceilings.MAX_LIMIT_FROM_MARKET_PCT == 10


def test_the_plans_limits_are_exactly_the_ceilings():
    assert ceilings.AT_MOST["account.max_drawdown_halt_pct"] == 10
    assert ceilings.AT_MOST["account.daily_loss_halt_pct"] == 3
    assert ceilings.AT_MOST["account.weekly_loss_halt_pct"] == 6
    assert ceilings.AT_MOST["per_trade.max_loss_pct"] == 4
    assert ceilings.AT_MOST["per_trade.max_loss_usd"] == 100
    assert ceilings.AT_LEAST["timing.close_before_expiry_days"] == 1
