"""Every risk rule: a perfect trade passes, and breaking one thing fails that rule alone."""

import dataclasses
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trader.config import load_config
from trader.data.company import CompanyFacts
from trader.models import Account, Clock, Contract, Leg, Proposal, Quote, Strategy
from trader.risk import ceilings, rules
from trader.risk.context import Context, OpenTrade
from trader.risk.engine import evaluate

D = Decimal
CONFIG = load_config()
# These tests check how every strategy is handled, including the spreads the owner has paused,
# so they use a copy of the config with all five allowed. The real config is checked separately.
REAL_CONFIG = CONFIG
CONFIG = CONFIG.model_copy(
    update={
        "profiles": {
            **CONFIG.profiles,
            "paper_10k": CONFIG.risk.model_copy(
                update={
                    "strategies_allowed": [
                        "long_call", "long_put", "debit_spread", "credit_spread", "iron_condor",
                    ]
                }
            ),
        }
    }
)  # fmt: skip
NOW = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)  # Monday, 10:30 in New York
TODAY = date(2026, 11, 30)
EXPIRY = date(2026, 12, 31)  # 31 days out


def weekdays(start, n):
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5 and d != date(2026, 12, 25):
            days.append(d)
        d += timedelta(days=1)
    return days


DAYS = weekdays(TODAY, 60)


def leg(side="buy", kind="call", strike="50", qty=1, expiry=EXPIRY):
    return Leg(side=side, type=kind, strike=D(strike), expiry=expiry, qty=qty)


def contract(kind="call", strike="50", bid="1.95", ask="2.00", expiry=EXPIRY, age=5, **changes):
    quote = Quote(symbol="X", bid=D(bid), ask=D(ask), at=NOW - timedelta(seconds=age))
    base = dict(
        symbol=f"AAPL-{kind}-{strike}", underlying="AAPL", type=kind, strike=D(strike),
        expiry=expiry, quote=quote, open_interest=500, volume=100, implied_volatility=None,
        delta=None,
    )  # fmt: skip
    return Contract(**{**base, **changes})


SHORT = contract(strike="55", bid="0.95", ask="1.00")


def proposal(**changes):
    base = dict(
        id="P-2026-11-30-001", created_at=NOW - timedelta(minutes=5), action="open",
        strategy="long_call", underlying="AAPL", legs=[leg()], limit_price=D("2.00"),
        thesis="t", expected={"direction": "up", "move_pct": D(4), "by": date(2026, 12, 10)},
        invalidation="i",
        exit_plan={"take_profit": "a", "stop": "b", "time_stop": date(2026, 12, 11)},
        confidence="low", sources=["s"],
        plain_summary={"max_loss_usd": D(200), "max_gain_usd": None, "breakeven": D(52),
                       "needs": "n"},
    )  # fmt: skip
    merged = {**base, **changes}
    merged["legs"] = [x.model_dump() for x in merged["legs"]]
    return Proposal.model_validate(merged, strict=False)


def spread(**changes):
    base = dict(
        strategy="debit_spread", legs=[leg(), leg("sell", strike="55")], limit_price=D("1.05"),
        plain_summary={"max_loss_usd": D(105), "max_gain_usd": D(395), "breakeven": D("51.05"),
                       "needs": "n"},
    )  # fmt: skip
    return proposal(**{**base, **changes})


def trade(tid="P-2026-11-20-001", underlying="MSFT", max_loss="200", opened=None, legs=None,
          strategy=Strategy.LONG_CALL, is_credit=False):  # fmt: skip
    return OpenTrade(
        id=tid, strategy=strategy, underlying=underlying, legs=legs or [leg()],
        opened_at=opened or NOW - timedelta(days=5), max_loss=D(max_loss), is_credit=is_credit,
    )  # fmt: skip


def context(**changes):
    contracts = changes.pop("contracts", [contract(), SHORT])
    account = changes.pop("account", {})
    clock = changes.pop("clock", {})
    base = dict(
        config=CONFIG, now=NOW,
        clock=Clock(**{**dict(at=NOW, is_open=True, next_open=NOW, next_close=NOW), **clock}),
        account=Account(**{**dict(kind="paper", equity=D(10000), cash=D(10000),
                                  options_buying_power=D(10000), options_level=3,
                                  can_trade=True), **account}),
        halt=None, halt_kinds=frozenset(), contracts=contracts, average_volume=1_000_000,
        earnings=CompanyFacts(symbol="AAPL", next_earnings=date(2027, 1, 27)),
        trading_days=DAYS, open_trades=[], working_trades=[], stock_value={}, entries_today=0,
        closing={}, ex_dividends=[],
        day_start_equity=D(10000), week_start_equity=D(10000), high_water_mark=D(10000),
    )  # fmt: skip
    return Context(**{**base, **changes})


def failures(p, c):
    return set(evaluate(p, c).failures)


def with_limits(section, **values):
    """The config with one limit changed. Only tightening is possible in a real file."""
    profile = CONFIG.risk
    part = getattr(profile, section).model_copy(update=values)
    risk = profile.model_copy(update={section: part})
    return CONFIG.model_copy(update={"profiles": {"paper_10k": risk}})


# --- a good trade passes everything -----------------------------------------------------


def test_a_good_single_option_passes():
    v = evaluate(proposal(), context())
    assert v.failures == {}
    assert v.allowed
    assert v.structure.max_loss == 200


def test_a_good_debit_spread_passes():
    assert failures(spread(), context()) == set()


def test_good_credit_trades_pass():
    legs = [leg("sell", strike="55"), leg(strike="60")]
    chain = [
        contract(strike="55", bid="1.95", ask="2.05"),
        contract(strike="60", bid="0.45", ask="0.49"),
    ]
    p = proposal(
        strategy="credit_spread", legs=legs, limit_price=D("1.45"),
        plain_summary={"max_loss_usd": D(355), "max_gain_usd": D(145), "breakeven": D("56.45"), "needs": "n"},
    )  # fmt: skip
    assert failures(p, context(contracts=chain)) == set()


def test_the_verdict_lists_every_failure_at_once():
    c = context(halt="manual", entries_today=3, clock={"is_open": False})
    assert {"no_halt", "max_new_entries", "market_open"} <= failures(proposal(), c)


def test_a_rule_that_crashes_counts_as_a_failure(monkeypatch):
    def boom(p, c):
        raise RuntimeError("oops")

    monkeypatch.setattr(rules, "ENTRY_RULES", (boom,))
    v = evaluate(proposal(), context())
    assert not v.allowed
    assert "couldn't be checked" in v.failures["boom"]


def test_no_rules_means_nothing_is_allowed(monkeypatch):
    monkeypatch.setattr(rules, "ENTRY_RULES", ())
    assert not evaluate(proposal(), context()).allowed


# --- one broken thing, one failed rule --------------------------------------------------


def opened(n, loss="100"):
    names = ("MSFT", "NVDA", "AMD", "XOM", "PFE", "CVX")
    return [trade(f"P-2026-11-2{i}-001", names[i], loss) for i in range(n)]


@pytest.mark.parametrize(
    ("rule", "change"),
    [
        ("market_open", {"clock": {"is_open": False}}),
        ("no_halt", {"halt": "manual"}),
        ("account_can_trade", {"account": {"can_trade": False}}),
        ("paper_only", {"account": {"kind": "live"}}),
        ("underlying_volume", {"average_volume": 999_999}),
        ("underlying_volume", {"average_volume": None}),
        ("legs_listed", {"contracts": [SHORT]}),
        ("legs_liquid", {"contracts": [contract(open_interest=499)]}),
        ("legs_liquid", {"contracts": [contract(open_interest=None)]}),
        ("legs_liquid", {"contracts": [contract(volume=99)]}),
        ("quotes_fresh", {"contracts": [contract(age=61)]}),
        ("quotes_fresh", {"contracts": [contract(age=-60)]}),
        ("max_open_positions", {"open_trades": opened(5)}),
        ("max_open_positions", {"open_trades": opened(3), "working_trades": opened(5)[3:]}),
        ("max_total_risk", {"open_trades": opened(4, "451")}),
        ("max_total_risk", {"open_trades": opened(2, "451"), "working_trades": opened(4, "451")[2:]}),
        ("max_new_entries", {"entries_today": 3}),
        ("daily_loss", {"day_start_equity": D("10309.28")}),  # 3% down
        ("daily_loss", {"day_start_equity": None}),
        ("weekly_loss", {"week_start_equity": D("10638.30")}),  # 6% down
        ("weekly_loss", {"week_start_equity": None}),
        ("drawdown", {"high_water_mark": D("11111.12")}),  # 10% down
        ("drawdown", {"high_water_mark": None}),
        ("enough_cash", {"account": {"cash": D("199.99")}}),
        ("enough_cash", {"account": {"options_buying_power": D("199.99")}}),
        ("earnings_clear", {"earnings": None}),
        ("earnings_clear", {"earnings": CompanyFacts(symbol="AAPL")}),
        ("earnings_clear", {"earnings": CompanyFacts(symbol="AAPL", next_earnings=date(2026, 12, 4))}),
        ("earnings_clear", {"earnings": CompanyFacts(symbol="AAPL", next_earnings=date(2026, 12, 16))}),
        ("earnings_clear", {"earnings": CompanyFacts(symbol="AAPL", next_earnings=date(2026, 12, 25))}),
        ("earnings_clear", {"earnings": CompanyFacts(symbol="MSFT", next_earnings=date(2027, 1, 27))}),
        ("price_current", {"contracts": [contract(bid="2.00", ask="2.01")]}),
        ("price_not_far", {"contracts": [contract(bid="1.70", ask="1.75")]}),
    ],
)  # fmt: skip
def test_a_bad_situation(rule, change):
    assert failures(proposal(), context(**change)) == {rule}


@pytest.mark.parametrize(
    ("rule", "change"),
    [
        ("proposal_fresh", {"created_at": NOW - timedelta(minutes=61)}),
        ("proposal_fresh", {"created_at": NOW + timedelta(minutes=2)}),
        ("price_in_cents", {"limit_price": D("2.005")}),
        ("summary_matches", {"plain_summary": {"max_loss_usd": D(150), "max_gain_usd": None, "breakeven": D(52), "needs": "n"}}),
        ("time_stop_ok", {"exit_plan": {"take_profit": "a", "stop": "b", "time_stop": TODAY}}),
        ("time_stop_ok", {"exit_plan": {"take_profit": "a", "stop": "b", "time_stop": date(2026, 12, 15)}}),
        ("time_stop_ok", {"exit_plan": {"take_profit": "a", "stop": "b", "time_stop": date(2026, 12, 5)}}),  # Saturday
    ],
)  # fmt: skip
def test_a_bad_proposal(rule, change):
    assert failures(proposal(**change), context()) == {rule}


def test_the_stock_must_be_on_the_list():
    p = proposal(underlying="KR")
    c = context(
        contracts=[contract(underlying="KR")],
        earnings=CompanyFacts(symbol="KR", next_earnings=date(2027, 1, 27)),
    )
    assert failures(p, c) == {"in_universe"}


@pytest.mark.parametrize("strategy", ["cash_secured_put", "covered_call", "stock_repair"])
def test_strategies_that_are_off(strategy):
    assert {"strategy_allowed", "structure_known"} <= failures(
        proposal(strategy=strategy), context()
    )


def test_a_forbidden_name_always_loses_even_if_listed_as_allowed():
    risk = CONFIG.risk.model_copy(update={"strategies_forbidden": ["long_call"]})
    c = context(config=CONFIG.model_copy(update={"profiles": {"paper_10k": risk}}))
    assert failures(proposal(), c) == {"strategy_allowed"}


def test_legs_that_do_not_match_the_strategy():
    f = failures(proposal(legs=[leg("sell")]), context())
    assert "structure_known" in f


@pytest.mark.parametrize(("level", "ok"), [(3, True), (2, False)])
def test_spreads_need_options_level_three(level, ok):
    c = context(account={"options_level": level})
    assert ("options_level" not in failures(spread(), c)) is ok


def test_buying_options_needs_level_two():
    assert failures(proposal(), context(account={"options_level": 2})) == set()
    assert failures(proposal(), context(account={"options_level": 1})) == {"options_level"}


@pytest.mark.parametrize(
    ("expiry", "ok"),
    [
        (date(2026, 12, 20), False),  # 20 days
        (date(2026, 12, 21), True),  # 21
        (date(2027, 1, 14), True),  # 45
        (date(2027, 1, 15), False),  # 46
    ],
)
def test_days_to_expiry(expiry, ok):
    p = proposal(legs=[leg(expiry=expiry)])
    f = failures(p, context(contracts=[contract(expiry=expiry)]))
    assert ("expiry_in_range" not in f) is ok


def test_the_time_stop_must_leave_room_before_expiry():
    c = context(config=with_limits("timing", close_before_expiry_days=21))
    assert failures(proposal(), c) == {"time_stop_ok"}


@pytest.mark.parametrize(("price", "qty", "ok"), [("4.00", 1, True), ("4.01", 1, False), ("2.00", 2, True), ("2.01", 2, False)])  # fmt: skip
def test_max_loss_per_trade(price, qty, ok):
    loss = D(price) * 100 * qty
    p = proposal(
        limit_price=D(price), legs=[leg(qty=qty)],
        plain_summary={"max_loss_usd": loss, "max_gain_usd": None, "breakeven": D(50) + D(price), "needs": "n"},
    )  # fmt: skip
    c = context(contracts=[contract(bid=str(D(price) - D("0.05")), ask=price)])
    assert failures(p, c) == (set() if ok else {"max_loss_per_trade"})


def test_max_loss_uses_the_legs_not_the_agents_number():
    lie = {"max_loss_usd": D(10), "max_gain_usd": None, "breakeven": D(55), "needs": "n"}
    p = proposal(limit_price=D("5.00"), plain_summary=lie)
    c = context(contracts=[contract(bid="4.95", ask="5.00")])
    assert failures(p, c) == {"max_loss_per_trade", "summary_matches"}


def test_a_dollar_limit_works_too():
    risk = CONFIG.profiles["live_tiny"]
    c = context(config=CONFIG.model_copy(update={"profiles": {"paper_10k": risk}}))
    f = failures(proposal(), c)
    assert "max_loss_per_trade" in f  # $200 is over the $100 limit


@pytest.mark.parametrize(
    ("other", "stock", "ok"),
    [("2800", "0", True), ("2800.01", "0", False), ("0", "2800", True), ("0", "2800.01", False), ("1400", "1400.01", False)],
)  # fmt: skip
def test_exposure_to_one_stock(other, stock, ok):
    trades = [trade(underlying="AAPL", max_loss=other)] if D(other) else []
    c = context(
        open_trades=trades, stock_value={"AAPL": D(stock)},
        config=with_limits("portfolio", max_total_risk_pct=100.0),
    )  # fmt: skip
    assert ("ticker_exposure" not in failures(proposal(), c)) is ok


def test_limits_are_exact():
    """Right at each limit is still allowed."""
    c = context(open_trades=opened(4, "450"), entries_today=2)
    assert failures(proposal(), c) == set()  # 4 x 450 + 200 = 2000 = 20%
    c = context(
        day_start_equity=D("10309.27"),
        week_start_equity=D("10638.29"),
        high_water_mark=D("11111.11"),
    )
    assert failures(proposal(), c) == set()


@pytest.mark.parametrize(
    ("bid", "ask", "rule"),
    [("1.81", "1.99", None), ("1.80", "1.99", "legs_liquid"), ("0", "2.00", "legs_liquid"), ("2.10", "2.00", "legs_liquid")],
)  # fmt: skip
def test_price_gap(bid, ask, rule):
    f = failures(proposal(), context(contracts=[contract(bid=bid, ask=ask)]))
    assert f == ({rule} if rule else set())


def test_a_spread_is_priced_at_the_worst_side():
    # Buy at 2.00, sell at 0.95: 1.05 is the real cost.
    assert failures(spread(limit_price=D("1.05")), context()) == set()
    assert "price_current" in failures(spread(limit_price=D("1.04")), context())


def test_a_credit_is_priced_at_the_worst_side():
    legs = [leg("sell", strike="55"), leg(strike="60")]
    chain = [
        contract(strike="55", bid="1.95", ask="2.05"),
        contract(strike="60", bid="0.45", ask="0.49"),
    ]
    for price, ok in (("1.46", True), ("1.47", False)):
        p = proposal(strategy="credit_spread", legs=legs, limit_price=D(price))
        assert ("price_current" not in failures(p, context(contracts=chain))) is ok


def test_an_earnings_trade_is_never_assumed():
    c = context(config=with_limits("timing", hold_through_earnings=True), earnings=None)
    assert "earnings_clear" not in failures(proposal(), c)
    assert CONFIG.risk.timing.hold_through_earnings is False


def test_earnings_margin():
    """Hold ends December 11. Five days of margin: the 16th fails, the 17th is fine."""
    assert ceilings.EARNINGS_MARGIN_DAYS == 5
    for day, ok in ((16, False), (17, True)):
        facts = CompanyFacts(symbol="AAPL", next_earnings=date(2026, 12, day))
        assert (failures(proposal(), context(earnings=facts)) == set()) is ok


def test_market_orders_are_never_allowed():
    assert failures(
        proposal(), context(config=with_limits("orders", option_order_types=["market"]))
    ) == {"order_type"}


@pytest.mark.parametrize(
    ("rule", "field", "equity"),
    [
        ("daily_loss", "day_start_equity", "9700"),
        ("weekly_loss", "week_start_equity", "9400"),
        ("drawdown", "high_water_mark", "9000"),
    ],
)
def test_a_loss_exactly_at_the_limit_stops_new_trades(rule, field, equity):
    """Starting from $10,000: $300 today, $600 this week, $1,000 from the high."""
    level = {
        "day_start_equity": D(equity),
        "week_start_equity": D(equity),
        "high_water_mark": D(equity),
    }
    c = context(account={"equity": D(equity)}, **{**level, field: D(10000)})
    assert failures(proposal(), c) == {rule}
    above = context(account={"equity": D(equity) + D("0.01")}, **{**level, field: D(10000)})
    assert failures(proposal(), above) == set()


# --- closing ----------------------------------------------------------------------------


def close(**changes):
    base = dict(
        action="close", closes="P-2026-11-20-001", legs=[leg("sell")], limit_price=D("1.95")
    )
    return proposal(**{**base, **changes})


def holding(**changes):
    return context(open_trades=[trade(underlying="AAPL", **changes)])


def test_a_good_close_passes():
    assert failures(close(), holding()) == set()


def test_a_close_skips_the_entry_limits():
    c = dataclasses.replace(
        holding(), entries_today=99, day_start_equity=D(99999), week_start_equity=None,
        average_volume=None, earnings=None, high_water_mark=D(99999),
        open_trades=[trade(underlying="AAPL"), *opened(6, "9999")],
    )  # fmt: skip
    assert failures(close(), c) == set()


def test_a_close_does_not_need_liquid_options():
    c = dataclasses.replace(holding(), contracts=[contract(open_interest=0, volume=0)])
    assert failures(close(), c) == set()


@pytest.mark.parametrize(
    ("rule", "change"),
    [
        ("market_open", {"clock": Clock(at=NOW, is_open=False, next_open=NOW, next_close=NOW)}),
        ("halt_allows_closes", {"halt": "ledger mismatch", "halt_kinds": frozenset({"mismatch"})}),
        ("quotes_fresh", {"contracts": [contract(age=61)]}),
        ("legs_listed", {"contracts": []}),
        ("price_current", {"contracts": [contract(bid="1.94", ask="2.00")]}),
        ("price_not_far", {"contracts": [contract(bid="2.50", ask="2.60")]}),
        ("not_same_day", {"open_trades": [trade(underlying="AAPL", opened=NOW - timedelta(minutes=30))],
                          "config": with_limits("timing", same_day_round_trips=False)}),
        ("closes_a_trade", {"open_trades": []}),
        ("closes_a_trade", {"open_trades": [trade(underlying="MSFT")]}),
    ],
)  # fmt: skip
def test_a_bad_close(rule, change):
    assert rule in failures(close(), dataclasses.replace(holding(), **change))


def test_same_day_is_judged_in_new_york():
    late_yesterday = datetime(2026, 11, 30, 4, 30, tzinfo=UTC)  # 11:30 PM on the 29th
    strict = with_limits("timing", same_day_round_trips=False)
    assert (
        failures(close(), dataclasses.replace(holding(opened=late_yesterday), config=strict))
        == set()
    )


@pytest.mark.parametrize(
    "legs",
    [
        [leg("buy")],  # same direction: adds risk
        [leg("sell", qty=2)],  # more than is held
        [leg("sell", strike="55")],  # a different option
        [leg("sell", "put")],
        [leg("sell"), leg("buy", strike="55")],  # extra leg
    ],
)
def test_a_close_must_mirror_the_trade(legs):
    assert "closes_a_trade" in failures(close(legs=legs), holding())


def test_closing_one_side_of_a_spread_is_refused():
    both = [leg(), leg("sell", strike="55")]
    held = holding(legs=both, strategy=Strategy.DEBIT_SPREAD)
    long_only = close(strategy="debit_spread", legs=[leg("sell")])
    assert "closes_a_trade" in failures(long_only, held)  # would leave a naked call
    whole = close(
        strategy="debit_spread", legs=[leg("sell"), leg("buy", strike="55")],
        limit_price=D("0.95"),
    )  # fmt: skip
    assert failures(whole, held) == set()


def test_part_of_a_position_can_be_closed():
    held = holding(legs=[leg(qty=3)])
    assert failures(close(legs=[leg("sell", qty=2)]), held) == set()


def test_closing_a_credit_trade_pays():
    legs = [leg("sell", strike="55"), leg(strike="60")]
    held = holding(legs=legs, strategy=Strategy.CREDIT_SPREAD, is_credit=True)
    chain = [
        contract(strike="55", bid="0.95", ask="1.00"),
        contract(strike="60", bid="0.20", ask="0.22"),
    ]
    buy_back = close(
        strategy="credit_spread", legs=[leg("buy", strike="55"), leg("sell", strike="60")],
        limit_price=D("0.80"),
    )  # fmt: skip
    c = dataclasses.replace(held, contracts=chain)
    assert failures(buy_back, c) == set()  # pay 1.00, receive 0.20
    cheap = buy_back.model_copy(update={"limit_price": D("0.79")})
    assert failures(cheap, c) == {"price_current"}


@pytest.mark.parametrize("action", ["roll", "adjust"])
def test_rolls_and_adjustments_are_not_built(action):
    v = evaluate(proposal(action=action, closes="P-2026-11-20-001"), holding())
    assert set(v.failures) == {"action_supported"}


# --- nothing is forgotten ---------------------------------------------------------------


def test_every_rule_has_a_test():
    import pathlib

    source = pathlib.Path(__file__).read_text(encoding="utf-8")
    for rule in {*rules.ENTRY_RULES, *rules.CLOSE_RULES}:
        assert f'"{rule.__name__}"' in source, f"{rule.__name__} has no test"


def test_every_numeric_limit_in_the_config_is_used_by_a_rule():
    import pathlib

    source = pathlib.Path(rules.__file__).read_text(encoding="utf-8")
    source += (pathlib.Path(rules.__file__).parents[1] / "data" / "screen.py").read_text("utf-8")
    for section in ("account", "per_trade", "portfolio", "orders", "liquidity", "timing"):
        for name in type(getattr(CONFIG.risk, section)).model_fields:
            stem = name.removesuffix("_pct").removesuffix("_usd")
            assert stem in source, f"no rule uses {section}.{name}"


# --- found by the Codex review, 2026-11-25 ----------------------------------------------


def test_a_close_counts_other_closes_already_in_progress():
    held = holding()
    assert failures(close(), dataclasses.replace(held, closing={"P-2026-11-20-001": 0})) == set()
    busy = dataclasses.replace(held, closing={"P-2026-11-20-001": 1})
    assert "closes_a_trade" in failures(close(), busy)


def test_stock_counts_toward_total_risk():
    c = context(stock_value={"MSFT": D(1800)})
    assert failures(proposal(), c) == set()  # 1,800 + 200 = 2,000
    c = context(stock_value={"MSFT": D("1800.01")})
    assert failures(proposal(), c) == {"max_total_risk"}


def test_an_unlimited_risk_blocks_new_trades():
    c = context(open_trades=[trade(max_loss="Infinity")])
    assert "max_total_risk" in failures(proposal(), c)


def test_the_rest_of_a_partly_filled_order_is_not_a_second_position():
    rest = dataclasses.replace(trade(underlying="NVDA", max_loss="100"), counts_as_position=False)
    c = context(open_trades=opened(4), working_trades=[rest])
    assert "max_open_positions" not in failures(proposal(), c)


# --- the owner's decision of 2026-11-25: closes that reduce risk ------------------------


@pytest.mark.parametrize(
    ("kinds", "ok"),
    [
        ({"drawdown"}, True),
        ({"drawdown", "manual"}, False),
        ({"manual"}, False),
        ({"mismatch"}, False),
        ({"unknown_orders"}, False),
        ({"unknown_fill"}, False),
        ({"order_unknown"}, False),
        ({"assignment"}, False),
        ({"unreadable"}, False),
        ({"something_new"}, False),
    ],
)
def test_which_halts_still_allow_closing(kinds, ok):
    c = dataclasses.replace(holding(), halt="halted", halt_kinds=frozenset(kinds))
    assert ("halt_allows_closes" not in failures(close(), c)) is ok


def test_a_drawdown_halt_still_blocks_new_trades():
    c = context(halt="10% below the high", halt_kinds=frozenset({"drawdown"}))
    assert "no_halt" in failures(proposal(), c)


def test_a_trade_can_be_closed_the_day_it_opened():
    assert CONFIG.risk.timing.same_day_round_trips is True
    assert failures(close(), holding(opened=NOW - timedelta(minutes=30))) == set()


def test_only_drawdown_halts_allow_closes_in_code():
    assert frozenset({"drawdown"}) == ceilings.CLOSES_ALLOWED_DURING


# --- the owner's decision of 2026-12-01: single calls and puts only, for now --------------


@pytest.mark.parametrize("strategy", ["debit_spread", "credit_spread", "iron_condor"])
def test_the_real_config_refuses_spreads_for_now(strategy):
    assert {Strategy.LONG_CALL, Strategy.LONG_PUT} == set(REAL_CONFIG.risk.strategies_allowed)
    c = context(config=REAL_CONFIG)
    p = spread() if strategy == "debit_spread" else spread(strategy=strategy)
    assert "strategy_allowed" in failures(p, c)


def test_the_real_config_still_allows_a_single_call():
    assert failures(proposal(), context(config=REAL_CONFIG)) == set()


# --- dividends: a sold call can be assigned the day before the stock's ex-dividend date --


@pytest.mark.parametrize(
    ("dates", "ok"),
    [
        (None, False),  # not known
        ([], True),  # pays none
        ([date(2026, 12, 1)], False),  # tomorrow
        ([date(2026, 12, 16)], False),  # within 5 days after the time stop of December 11
        ([date(2026, 12, 17)], True),
        ([date(2026, 8, 31), date(2026, 11, 30)], True),  # today: the risk was yesterday
        ([date(2026, 11, 2)], False),  # only one, so nobody can tell when the next is
        ([date(2026, 6, 10), date(2026, 9, 10)], False),  # not announced, usually due now
        ([date(2026, 8, 10), date(2026, 11, 9)], True),  # next one is due in February
        ([date(2026, 3, 2), date(2026, 6, 1)], False),  # overdue, so it could come any day
        ([date(2026, 7, 10), date(2026, 10, 9), date(2027, 1, 8)], True),  # announced, later
        # One is announced for January, but the usual one is due December 11. It may be a special.
        ([date(2026, 6, 10), date(2026, 9, 10), date(2027, 1, 8)], False),
    ],
)
def test_dividends_near_a_sold_call(dates, ok):
    found = failures(spread(), context(ex_dividends=dates))
    assert found == (set() if ok else {"dividend_clear"})


def test_dividends_dont_matter_without_a_sold_call():
    c = context(ex_dividends=None)
    assert failures(proposal(), c) == set()
    puts = [contract(type="put"), contract(type="put", strike="55", bid="4.95", ask="5.00")]
    bull = proposal(
        strategy="credit_spread", limit_price=D("2.95"),
        legs=[leg("sell", kind="put", strike="55"), leg("buy", kind="put")],
        plain_summary={"max_loss_usd": D(205), "max_gain_usd": D(295), "breakeven": D("52.05"),
                       "needs": "n"},
    )  # fmt: skip
    assert "dividend_clear" not in failures(bull, context(ex_dividends=None, contracts=puts))


# --- closing what an assignment leaves behind -------------------------------------------


@pytest.mark.parametrize(
    ("held", "sell", "is_credit"), [("buy", "sell", True), ("sell", "buy", False)]
)
def test_the_last_leg_of_a_spread_pays_or_costs_by_its_own_side(held, sell, is_credit):
    """Selling a leftover option brings money in, even if the whole trade was a credit."""
    t = trade(
        underlying="AAPL", legs=[leg(held)], strategy=Strategy.CREDIT_SPREAD, is_credit=is_credit
    )
    p = proposal(
        action="close", closes=t.id, strategy="credit_spread", legs=[leg(sell)],
        limit_price=D("1.95") if sell == "sell" else D("2.00"),
    )  # fmt: skip
    c = context(open_trades=[t])
    assert rules.receives_money(p, c) is (sell == "sell")
    assert failures(p, c) == set()
