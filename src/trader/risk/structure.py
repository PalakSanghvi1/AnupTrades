"""Work out what a trade can lose from its legs. Anything not recognized is rejected.

Prices are per share; one option covers 100 shares. `price` is what is paid for a debit
strategy and what is received for a credit strategy, always as a positive number.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from trader.models import Leg, Strategy

SHARES = 100


class Unclassifiable(Exception):
    """The legs don't match the strategy, or the loss can't be worked out."""


@dataclass(frozen=True)
class Structure:
    max_loss: Decimal  # dollars, for the whole trade
    max_gain: Decimal | None  # dollars; None means no fixed maximum
    breakevens: list[Decimal]  # stock prices at expiry
    is_credit: bool


def _check(ok: bool, why: str) -> None:
    if not ok:
        raise Unclassifiable(why)


def _same_expiry_and_qty(legs: Sequence[Leg]) -> int:
    _check(len({x.expiry for x in legs}) == 1, "all legs must expire on the same day")
    _check(len({x.qty for x in legs}) == 1, "all legs must have the same quantity")
    return legs[0].qty


def _split(legs: Sequence[Leg]) -> tuple[Leg, Leg]:
    """(bought, sold) for a two-leg trade on one kind of option."""
    _check(len(legs) == 2, "a spread has two legs")
    _check(legs[0].type == legs[1].type, "both legs must be calls, or both puts")
    bought = [x for x in legs if x.side == "buy"]
    sold = [x for x in legs if x.side == "sell"]
    _check(len(bought) == 1 and len(sold) == 1, "a spread buys one leg and sells the other")
    _check(bought[0].strike != sold[0].strike, "the strikes must differ")
    return bought[0], sold[0]


def _single(kind: str) -> Callable[[Sequence[Leg], Decimal], Structure]:
    def analyze_single(legs: Sequence[Leg], price: Decimal) -> Structure:
        _check(len(legs) == 1, f"a long {kind} has one leg")
        x = legs[0]
        _check(x.side == "buy" and x.type == kind, f"the leg must be a bought {kind}")
        loss = price * SHARES * x.qty
        if kind == "call":
            return Structure(loss, None, [x.strike + price], False)
        _check(price < x.strike, "a put that costs its whole strike can't make money")
        return Structure(loss, (x.strike - price) * SHARES * x.qty, [x.strike - price], False)

    return analyze_single


def _debit_spread(legs: Sequence[Leg], price: Decimal) -> Structure:
    qty = _same_expiry_and_qty(legs)
    bought, sold = _split(legs)
    nearer = bought.strike < sold.strike if bought.type == "call" else bought.strike > sold.strike
    _check(nearer, "those legs make a credit spread, not a debit spread")
    width = abs(sold.strike - bought.strike)
    _check(price < width, "paying the full width or more can't make money")
    breakeven = bought.strike + price if bought.type == "call" else bought.strike - price
    scale = SHARES * qty
    return Structure(price * scale, (width - price) * scale, [breakeven], False)


def _credit_spread(legs: Sequence[Leg], price: Decimal) -> Structure:
    qty = _same_expiry_and_qty(legs)
    bought, sold = _split(legs)
    nearer = sold.strike < bought.strike if sold.type == "call" else sold.strike > bought.strike
    _check(nearer, "those legs make a debit spread, not a credit spread")
    width = abs(sold.strike - bought.strike)
    _check(price < width, "receiving the full width or more isn't a real price")
    breakeven = sold.strike + price if sold.type == "call" else sold.strike - price
    scale = SHARES * qty
    return Structure((width - price) * scale, price * scale, [breakeven], True)


def _iron_condor(legs: Sequence[Leg], price: Decimal) -> Structure:
    _check(len(legs) == 4, "an iron condor has four legs")
    qty = _same_expiry_and_qty(legs)

    def one(side: str, kind: str) -> Leg:
        found = [x for x in legs if x.side == side and x.type == kind]
        _check(len(found) == 1, f"an iron condor has one {side} {kind}")
        return found[0]

    put_low, put_high = one("buy", "put"), one("sell", "put")
    call_low, call_high = one("sell", "call"), one("buy", "call")
    ordered = put_low.strike < put_high.strike < call_low.strike < call_high.strike
    _check(ordered, "the strikes must run: bought put, sold put, sold call, bought call")
    put_width = put_high.strike - put_low.strike
    call_width = call_high.strike - call_low.strike
    width = max(put_width, call_width)
    _check(price < width, "receiving the full width or more isn't a real price")
    scale = SHARES * qty
    # A side whose width is no more than the credit can't lose, so it has no breakeven.
    breakevens = [put_high.strike - price] if price < put_width else []
    breakevens += [call_low.strike + price] if price < call_width else []
    return Structure((width - price) * scale, price * scale, breakevens, True)


_ANALYZERS: dict[Strategy, Callable[[Sequence[Leg], Decimal], Structure]] = {
    Strategy.LONG_CALL: _single("call"),
    Strategy.LONG_PUT: _single("put"),
    Strategy.DEBIT_SPREAD: _debit_spread,
    Strategy.CREDIT_SPREAD: _credit_spread,
    Strategy.IRON_CONDOR: _iron_condor,
}


def analyze(strategy: Strategy, legs: Sequence[Leg], price: Decimal) -> Structure:
    if strategy not in _ANALYZERS:
        raise Unclassifiable(f"there is no loss calculation for {strategy}")
    _check(price > 0, "the price must be above zero")
    return _ANALYZERS[strategy](legs, price)
