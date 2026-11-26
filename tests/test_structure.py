"""Max loss, max gain and breakevens come from the legs, never from the agent's numbers."""

from datetime import date
from decimal import Decimal

import pytest

from trader.models import Leg, Strategy
from trader.risk.structure import Unclassifiable, analyze

D = Decimal
EXPIRY = date(2026, 12, 18)


def leg(side, kind, strike, qty=1, expiry=EXPIRY):
    return Leg(side=side, type=kind, strike=D(str(strike)), expiry=expiry, qty=qty)


BULL_CALL = [leg("buy", "call", 50), leg("sell", "call", 55)]
BEAR_PUT = [leg("buy", "put", 55), leg("sell", "put", 50)]
BEAR_CALL = [leg("sell", "call", 50), leg("buy", "call", 55)]
BULL_PUT = [leg("sell", "put", 55), leg("buy", "put", 50)]
CONDOR = [
    leg("buy", "put", 40), leg("sell", "put", 45), leg("sell", "call", 55), leg("buy", "call", 62),
]  # fmt: skip


@pytest.mark.parametrize(
    ("strategy", "legs", "price", "loss", "gain", "breakevens", "credit"),
    [
        ("long_call", [leg("buy", "call", 50)], "1.85", 185, None, ["51.85"], False),
        ("long_call", [leg("buy", "call", 50, qty=2)], "1.85", 370, None, ["51.85"], False),
        ("long_put", [leg("buy", "put", 50)], "1.85", 185, 4815, ["48.15"], False),
        # The plan's own example: $185 at risk, $315 to gain, breakeven 51.85.
        ("debit_spread", BULL_CALL, "1.85", 185, 315, ["51.85"], False),
        ("debit_spread", BULL_CALL[::-1], "1.85", 185, 315, ["51.85"], False),
        ("debit_spread", BEAR_PUT, "2.00", 200, 300, ["53.00"], False),
        ("credit_spread", BEAR_CALL, "1.50", 350, 150, ["51.50"], True),
        ("credit_spread", BULL_PUT, "1.50", 350, 150, ["53.50"], True),
        # The wider side of a condor sets the risk: 7 wide, less 2.00 received.
        ("iron_condor", CONDOR, "2.00", 500, 200, ["43.00", "57.00"], True),
    ],
)
def test_the_numbers(strategy, legs, price, loss, gain, breakevens, credit):
    r = analyze(Strategy(strategy), legs, D(price))
    assert r.max_loss == loss
    assert r.max_gain == gain
    assert r.breakevens == [D(b) for b in breakevens]
    assert r.is_credit is credit


@pytest.mark.parametrize(
    ("strategy", "legs", "price"),
    [
        # wrong number, side or kind of legs
        ("long_call", [leg("sell", "call", 50)], "1"),  # a naked call
        ("long_call", [leg("buy", "put", 50)], "1"),
        ("long_put", [leg("sell", "put", 50)], "1"),  # an uncovered put
        ("long_put", [leg("buy", "call", 50)], "1"),
        ("long_call", BULL_CALL, "1"),
        ("debit_spread", [leg("buy", "call", 50)], "1"),
        ("debit_spread", [leg("buy", "call", 50), leg("buy", "call", 55)], "1"),
        ("debit_spread", [leg("sell", "call", 50), leg("sell", "call", 55)], "1"),
        ("debit_spread", [leg("buy", "call", 50), leg("sell", "put", 55)], "1"),
        # a credit spread called a debit spread, and the other way round
        ("debit_spread", BEAR_CALL, "1"),
        ("debit_spread", BULL_PUT, "1"),
        ("credit_spread", BULL_CALL, "1"),
        ("credit_spread", BEAR_PUT, "1"),
        # different expiries: the long side can end before the short side
        (
            "debit_spread",
            [leg("buy", "call", 50), leg("sell", "call", 55, expiry=date(2027, 1, 15))],
            "1",
        ),
        # more sold than bought: uncovered
        ("credit_spread", [leg("sell", "call", 50, qty=2), leg("buy", "call", 55)], "1"),
        ("debit_spread", [leg("buy", "call", 50), leg("sell", "call", 55, qty=2)], "1"),
        # prices that would mean no risk, or nonsense
        ("debit_spread", BULL_CALL, "5.00"),
        ("debit_spread", BULL_CALL, "6.00"),
        ("credit_spread", BEAR_CALL, "5.00"),
        ("credit_spread", BEAR_CALL, "7.00"),
        ("long_put", [leg("buy", "put", 5)], "5.00"),
        ("iron_condor", CONDOR, "7.00"),
        # condors that aren't
        ("iron_condor", CONDOR[:2], "1"),
        ("iron_condor", BULL_CALL + BEAR_CALL, "1"),
        (
            "iron_condor",
            [
                leg("buy", "put", 40),
                leg("sell", "put", 55),
                leg("sell", "call", 50),
                leg("buy", "call", 62),
            ],
            "1",
        ),
        (
            "iron_condor",
            [
                leg("sell", "put", 40),
                leg("buy", "put", 45),
                leg("buy", "call", 55),
                leg("sell", "call", 62),
            ],
            "1",
        ),
        ("iron_condor", [*CONDOR[:3], leg("buy", "call", 62, qty=2)], "1"),
        ("iron_condor", [*CONDOR[:3], leg("buy", "call", 62, expiry=date(2027, 1, 15))], "1"),
        # strategies that exist but have no loss calculation here
        ("cash_secured_put", [leg("sell", "put", 50)], "1"),
        ("covered_call", [leg("sell", "call", 50)], "1"),
        ("stock_repair", [leg("buy", "call", 50)], "1"),
    ],
)
def test_anything_else_is_rejected(strategy, legs, price):
    with pytest.raises(Unclassifiable):
        analyze(Strategy(strategy), legs, D(price))


@pytest.mark.parametrize("strategy", ["debit_spread", "credit_spread", "iron_condor"])
def test_quantity_scales_the_loss(strategy):
    legs = {"debit_spread": BULL_CALL, "credit_spread": BEAR_CALL, "iron_condor": CONDOR}[strategy]
    one = analyze(Strategy(strategy), legs, D("1.50"))
    three = analyze(Strategy(strategy), [x.model_copy(update={"qty": 3}) for x in legs], D("1.50"))
    assert three.max_loss == one.max_loss * 3
    assert three.max_gain == one.max_gain * 3


def brute_force_worst(legs, price, credit):
    """Profit at expiry for every stock price from 0 to 200, worst case, in dollars."""
    worst = None
    for cents in range(0, 20001, 25):
        s = D(cents) / 100
        value = D(0)
        for x in legs:
            intrinsic = max(s - x.strike, D(0)) if x.type == "call" else max(x.strike - s, D(0))
            value += intrinsic * x.qty * (1 if x.side == "buy" else -1)
        profit = (value + (price if credit else -price) * legs[0].qty) * 100
        worst = profit if worst is None else min(worst, profit)
    return -worst


@pytest.mark.parametrize(
    ("strategy", "legs", "price"),
    [
        ("long_call", [leg("buy", "call", 50)], "1.85"),
        ("long_put", [leg("buy", "put", 50)], "1.85"),
        ("debit_spread", BULL_CALL, "1.85"),
        ("debit_spread", BEAR_PUT, "2.00"),
        ("credit_spread", BEAR_CALL, "1.50"),
        ("credit_spread", BULL_PUT, "1.50"),
        ("iron_condor", CONDOR, "2.00"),
    ],
)
def test_the_max_loss_matches_every_possible_stock_price(strategy, legs, price):
    r = analyze(Strategy(strategy), legs, D(price))
    assert r.max_loss == brute_force_worst(legs, D(price), r.is_credit)


def test_a_lopsided_condor_only_has_the_breakevens_that_exist():
    """A $1-wide put side with a $2 credit can't lose, so there is no lower breakeven."""
    legs = [
        leg("buy", "put", 45),
        leg("sell", "put", 46),
        leg("sell", "call", 55),
        leg("buy", "call", 60),
    ]
    r = analyze(Strategy("iron_condor"), legs, D("2.00"))
    assert r.max_loss == 300
    assert r.breakevens == [D("57.00")]


def test_a_condor_side_exactly_as_wide_as_the_credit_breaks_even_at_its_bought_strike():
    legs = [
        leg("buy", "put", 45),
        leg("sell", "put", 46),
        leg("sell", "call", 55),
        leg("buy", "call", 60),
    ]
    r = analyze(Strategy("iron_condor"), legs, D("1.00"))
    assert r.breakevens == [D("45.00"), D("56.00")]
