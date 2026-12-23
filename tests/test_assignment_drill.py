"""The assignment rehearsal the owner asked for before spreads come back.

A put credit spread is opened, the sold put is assigned overnight, and the account wakes up
holding 100 shares. Everything here is pretend; each step is the one a person would take.
See kb/trading/assignment.md for the same steps in words.
"""

from decimal import Decimal

import pytest
from test_execution import EXPIRY, Rig, event
from test_stock_close import StockBroker

from trader.models import Contract, Position, Quote, State

D = Decimal
SPREAD, LEFTOVER = "P-2026-11-30-001", "P-2026-12-01-001"
PUT50, PUT45 = "AAPL261231P00050000", "AAPL261231P00045000"


class PutBroker(StockBroker):
    """The pretend broker, with puts: the $50 put we sell and the $45 put that protects us."""

    def __init__(self):
        super().__init__()
        self.quotes = {"50": ("1.95", "2.00"), "45": ("0.75", "0.80")}
        self.trade_price = D("44.00")
        self.fill_price = D("43.90")

    def chain(self, underlying, first, last):
        return [
            Contract(
                symbol=f"{underlying}261231P{int(k) * 1000:08d}", underlying=underlying, type="put",
                strike=D(k), expiry=EXPIRY, open_interest=5000, volume=500,
                quote=Quote(symbol="X", bid=D(b), ask=D(a), at=self.now),
                implied_volatility=None, delta=None,
            )
            for k, (b, a) in self.quotes.items()
        ]  # fmt: skip

    def positions(self):
        return [
            Position(symbol=s, underlying="AAPL", asset="stock" if len(s) < 6 else "option", qty=q,
                     avg_price=D(1))
            for s, q in self.held.items() if q
        ]  # fmt: skip


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path / "state")
    r.broker = PutBroker()
    return r


def put(side, strike):
    return {"side": side, "type": "put", "strike": strike, "expiry": "2026-12-31", "qty": 1}


def open_spread(rig):
    """Sell the $50 put, buy the $45 put, receive $1.15: at most $385 can be lost."""
    rig.write(
        SPREAD, strategy="credit_spread", legs=[put("sell", 50), put("buy", 45)], limit_price=1.15,
        plain_summary={"max_loss_usd": 385, "max_gain_usd": 115, "breakeven": 48.85, "needs": "n"},
    )  # fmt: skip
    verdict = rig.ex.propose(SPREAD)
    assert verdict.allowed, verdict.reason
    rig.ex.execute()
    assert rig.state_of(SPREAD) is State.FILLED
    assert rig.broker.held == {PUT50: -1, PUT45: 1}


def assign(rig):
    """Overnight, the buyer of the $50 put uses it: we must buy 100 shares at $50."""
    rig.later(days=1)
    rig.broker.held = {PUT45: 1, "AAPL": 100}
    rig.broker.acts = [event("assignment", PUT50, 1, "a1"), event("stock_trade", "AAPL", 100, "a2")]
    # The stock is well below both strikes, so the protective put is worth a lot.
    rig.broker.quotes = {"50": ("5.95", "6.05"), "45": ("1.40", "1.50")}


def test_the_whole_rehearsal(rig):
    open_spread(rig)
    assign(rig)

    # 1. The next look at the account notices, records it and halts. The records still agree.
    r = rig.ex.reconcile()
    assert r.problems == []
    assert rig.halts.kinds() == {"assignment"}
    assert rig.ledger.expected_positions() == {PUT45: 1, "AAPL": 100}

    # 2. The trade now holds only the protective put, and no sold option is left uncovered.
    (t,) = rig.ledger.open_trades()
    assert [(x.side, x.strike) for x in t.legs] == [("buy", 45)]
    assert t.max_loss == D(385)  # never "unlimited"

    # 3. While halted, the agent can do nothing, not even sell what's left.
    rig.write(LEFTOVER, action="close", closes=SPREAD, strategy="credit_spread",
              legs=[put("sell", 45)], limit_price=1.40)  # fmt: skip
    blocked = rig.ex.propose(LEFTOVER)
    assert "halt_allows_closes" in blocked.failures

    # 4. The owner sells the shares and then clears the halt.
    row = rig.ex.close_stock("AAPL", env={})
    assert (row.side, row.qty, row.status) == ("sell", 100, "filled")
    assert rig.ledger.expected_positions() == {PUT45: 1}
    assert rig.halts.resume(at=rig.broker.now, env={})

    # 5. The leftover put is sold through the normal checks, and it brings money in.
    again = "P-2026-12-01-002"
    rig.write(again, action="close", closes=SPREAD, strategy="credit_spread",
              legs=[put("sell", 45)], limit_price=1.40)  # fmt: skip
    verdict = rig.ex.propose(again)
    assert verdict.allowed, verdict.reason
    rig.ex.execute()
    assert rig.state_of(again) is State.FILLED
    ticket = rig.broker.sent[-1]
    assert ticket.limit_price == D("-1.40")  # negative: we receive
    assert [(x.symbol, x.side, x.opening) for x in ticket.legs] == [(PUT45, "sell", False)]

    # 6. Nothing is left, the records agree and nothing is halted.
    assert rig.ledger.open_trades() == []
    assert rig.ledger.expected_positions() == {}
    assert rig.ex.reconcile().problems == []
    assert rig.halts.active() is None


def test_a_leftover_put_cant_be_given_away(rig):
    """The price checks still protect the last leg: a limit far under the bid is refused."""
    open_spread(rig)
    assign(rig)
    rig.ex.reconcile()
    rig.ex.close_stock("AAPL", env={})
    rig.halts.resume(at=rig.broker.now, env={})
    rig.write(LEFTOVER, action="close", closes=SPREAD, strategy="credit_spread",
              legs=[put("sell", 45)], limit_price=0.50)  # fmt: skip
    assert set(rig.ex.propose(LEFTOVER).failures) == {"price_not_far"}
    rig.write("P-2026-12-01-002", action="close", closes=SPREAD, strategy="credit_spread",
              legs=[put("sell", 45)], limit_price=1.60)  # fmt: skip
    assert set(rig.ex.propose("P-2026-12-01-002").failures) == {"price_current"}


def result(shares_sold_at, put_sold_at):
    """Dollars made or lost overall: $115 received, 100 shares bought at $50, then both sold."""
    return 115 - 5000 + 100 * (D(str(shares_sold_at)) + D(str(put_sold_at)))


def test_the_planned_loss_holds_while_both_are_held_or_sold_together():
    for stock in (D(44), D(30), D(1)):
        assert result(stock, max(D(45) - stock, D(0))) >= -385


def test_selling_them_at_different_times_can_lose_more():
    """Why the written steps say to do both in one sitting."""
    assert result("43.90", "0.10") == -485  # shares sold, then the stock bounced


def test_closing_the_whole_spread_normally_still_pays(rig):
    open_spread(rig)
    rig.later(days=1)
    rig.broker.quotes = {"50": ("0.95", "1.00"), "45": ("0.35", "0.40")}
    rig.write(LEFTOVER, action="close", closes=SPREAD, strategy="credit_spread",
              legs=[put("buy", 50), put("sell", 45)], limit_price=0.65)  # fmt: skip
    verdict = rig.ex.propose(LEFTOVER)
    assert verdict.allowed, verdict.reason
    rig.ex.execute()
    assert rig.broker.sent[-1].limit_price == D("0.65")  # positive: we pay
    assert rig.ledger.open_trades() == []


def test_a_sold_put_doesnt_need_dividend_dates(rig):
    rig.broker.ex_dividends = lambda *a: pytest.fail("asked about dividends")
    open_spread(rig)
