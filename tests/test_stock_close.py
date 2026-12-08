"""Closing stock left by an assignment or exercise: owner only, recorded before it's sent."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_execution import CALL50, START, FakeBroker, Rig

from trader import cli
from trader.brokers.base import BrokerError, OrderRejected
from trader.execution.executor import StockCloseRefused, stock_limit
from trader.execution.halts import Halts, NotOwner
from trader.ledger.store import LedgerError
from trader.models import BrokerOrder, Clock, Event, LegFill, StockOrder, Trade

D = Decimal
OWNER: dict[str, str] = {}


class StockBroker(FakeBroker):
    def __init__(self):
        super().__init__()
        self.trade_price, self.trade_age = D("20.00"), 0
        self.close_in = timedelta(hours=5)
        self.stock_behavior = "fill"
        self.fill_price = D("19.95")
        self.stock_sent = []
        self.on_submit = None

    def clock(self):
        return Clock(at=self.now, is_open=self.is_open, next_open=self.now + timedelta(days=1),
                     next_close=self.now + self.close_in)  # fmt: skip

    def last_trades(self, symbols):
        at = self.now - timedelta(seconds=self.trade_age)
        return {s: Trade(symbol=s, price=self.trade_price, at=at) for s in symbols}

    def submit_stock(self, ticket):
        if self.on_submit:
            self.on_submit()
        self.stock_sent.append(ticket)
        if self.stock_behavior == "down":
            raise BrokerError("couldn't reach Alpaca")
        if self.stock_behavior == "refuse":
            raise OrderRejected("not allowed")
        cid = ticket.client_order_id
        self.orders[cid] = (ticket, self._stock_order(ticket, "working", 0))
        if self.stock_behavior == "lost":
            raise BrokerError("couldn't reach Alpaca")
        if self.stock_behavior == "fill":
            self.fill_stock(cid, ticket.qty)
        elif self.stock_behavior == "partial":
            self.fill_stock(cid, ticket.qty // 2)
        elif self.stock_behavior == "reject":
            self.orders[cid] = (ticket, self._stock_order(ticket, "rejected", 0))
        return self.orders[cid][1]

    def _stock_order(self, ticket, status, filled, price="auto"):
        avg = (self.fill_price if filled else None) if price == "auto" else price
        leg = LegFill(symbol=ticket.symbol, side=ticket.side, qty=filled, avg_price=avg)
        return BrokerOrder(client_order_id=ticket.client_order_id, broker_order_id="S1",
                           status=status, legs=[leg])  # fmt: skip

    def fill_stock(self, cid, qty, status=None, price="auto"):
        ticket, before = self.orders[cid]
        change = (qty - before.legs[0].qty) * (1 if ticket.side == "buy" else -1)
        self.held[ticket.symbol] = self.held.get(ticket.symbol, 0) + change
        status = status or ("filled" if qty == ticket.qty else "partial")
        self.orders[cid] = (ticket, self._stock_order(ticket, status, qty, price))


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path / "state")
    r.broker = StockBroker()
    return r


def assigned(rig, shares=100):
    """Stock arrived from an assignment or exercise; the records agree and trading halted."""
    rig.broker.held = {"AAPL": shares}
    rig.ledger.add_event(Event(id="t1", at=START - timedelta(days=1), kind="stock_trade",
                               symbol="AAPL", qty=shares))  # fmt: skip
    rig.halts.set("assignment", "options were assigned or exercised", by="reconcile", at=START)


def close(rig, symbol="AAPL", **kw):
    return rig.ex.close_stock(symbol, env=OWNER, **kw)


# --- the normal path --------------------------------------------------------------------


def test_long_stock_is_sold_and_the_halt_stays(rig):
    assigned(rig, 100)
    row = close(rig)
    (ticket,) = rig.broker.stock_sent
    assert (ticket.symbol, ticket.side, ticket.qty) == ("AAPL", "sell", 100)
    assert ticket.limit_price == D("19.80")  # 1% under the last trade
    assert ticket.client_order_id == row.id == "S-2026-11-30-001"
    assert (row.status, row.filled_qty, row.avg_price) == ("filled", 100, D("19.95"))
    assert row.reference_price == D("20.00") and row.by == "owner"
    assert "AAPL" not in rig.ledger.expected_positions()
    assert rig.ex.reconcile().problems == []
    assert "assign" in rig.halts.active()  # the owner still decides when to resume


def test_short_stock_is_bought_back(rig):
    assigned(rig, -100)
    row = close(rig)
    (ticket,) = rig.broker.stock_sent
    assert (ticket.side, ticket.qty, ticket.limit_price) == ("buy", 100, D("20.20"))
    assert row.status == "filled"
    assert "AAPL" not in rig.ledger.expected_positions()


def test_part_of_the_stock_can_be_closed_and_ids_count_up(rig):
    assigned(rig, 100)
    first = close(rig, qty=40)
    second = close(rig)
    assert [t.qty for t in rig.broker.stock_sent] == [40, 60]
    assert (first.id, second.id) == ("S-2026-11-30-001", "S-2026-11-30-002")
    assert "AAPL" not in rig.ledger.expected_positions()


def test_the_order_is_written_down_before_it_is_sent(rig):
    assigned(rig)
    seen = []
    rig.broker.on_submit = lambda: seen.append(dict(rig.ledger.stock_orders()))
    close(rig)
    ((row,),) = [list(s.values()) for s in seen]
    assert row.status == "submitted"


# --- prices -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "last", "chosen", "expected"),
    [
        ("sell", "20.00", None, "19.80"),
        ("buy", "20.00", None, "20.20"),
        ("sell", "171.234", None, "169.52"),  # rounded down, so it's still marketable
        ("buy", "171.234", None, "172.95"),  # rounded up
        ("sell", "20.00", "18.00", "18.00"),  # 10% through is the most
        ("buy", "20.00", "22.00", "22.00"),
        ("sell", "20.00", "25.00", "25.00"),  # above the market just waits
    ],
)
def test_stock_limit_prices(side, last, chosen, expected):
    assert stock_limit(side, D(last), None if chosen is None else D(chosen)) == D(expected)


@pytest.mark.parametrize(
    ("side", "chosen"), [("sell", "17.99"), ("buy", "22.01"), ("sell", "19.555"), ("sell", "0")]
)
def test_a_limit_too_far_through_or_not_in_cents_is_refused(side, chosen):
    with pytest.raises(StockCloseRefused):
        stock_limit(side, D("20.00"), D(chosen))


def test_the_owners_limit_is_used(rig):
    assigned(rig)
    close(rig, limit=D("19.50"))
    assert rig.broker.stock_sent[0].limit_price == D("19.50")


# --- refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [{"CLAUDECODE": "1"}, {"CLAUDE_CODE_REMOTE": "true"}, {"TRADER_ROLE": "trader"},
     {"CLAUDECODE": ""}],  # blanking the marker doesn't get past
)  # fmt: skip
def test_an_agent_cannot_close_stock(rig, env):
    assigned(rig)
    with pytest.raises(NotOwner):
        rig.ex.close_stock("AAPL", env=env)
    assert rig.broker.stock_sent == [] and rig.ledger.stock_orders() == {}


def refused(rig, match, **kw):
    with pytest.raises(StockCloseRefused, match=match):
        close(rig, **kw)
    assert rig.broker.stock_sent == []
    assert rig.ledger.stock_orders() == {}


def test_records_that_disagree_refuse(rig):
    assigned(rig, 100)
    rig.broker.held["AAPL"] = 200
    refused(rig, "records")


def test_no_stock_refuses(rig):
    refused(rig, "no AAPL")


def test_an_option_isnt_stock(rig):
    rig.broker.held = {CALL50: 1}
    refused(rig, "isn't stock", symbol=CALL50)


@pytest.mark.parametrize("qty", [101, 0])
def test_more_than_is_held_refuses(rig, qty):
    assigned(rig, 100)
    refused(rig, "shares", qty=qty)


def test_a_closed_market_refuses(rig):
    assigned(rig)
    rig.broker.is_open = False
    refused(rig, "closed")


def test_too_close_to_the_bell_refuses(rig):
    assigned(rig)
    rig.broker.close_in = timedelta(minutes=4)
    refused(rig, "close")


def test_an_old_last_trade_refuses(rig):
    assigned(rig)
    rig.broker.trade_age = 61
    refused(rig, "60 seconds")


def test_a_stock_under_a_dollar_refuses(rig):
    assigned(rig)
    rig.broker.trade_price = D("0.90")
    refused(rig, "under \\$1")


def test_another_order_on_the_stock_refuses(rig):
    assigned(rig)
    rig.broker.stray_orders = [BrokerOrder(client_order_id="web", broker_order_id="W1",
                                           status="working",
                                           legs=[LegFill(symbol="AAPL", side="sell", qty=0,
                                                         avg_price=None)])]  # fmt: skip
    refused(rig, "already waiting")


def test_an_earlier_order_still_working_refuses(rig):
    assigned(rig)
    rig.broker.stock_behavior = "partial"
    close(rig)
    with pytest.raises(StockCloseRefused, match="still working"):
        close(rig)
    assert len(rig.broker.stock_sent) == 1


# --- when the answer is lost or odd -----------------------------------------------------


def test_a_refused_order_is_recorded_as_rejected(rig):
    assigned(rig)
    rig.broker.stock_behavior = "refuse"
    row = close(rig)
    assert row.status == "rejected" and "not allowed" in row.reason
    assert "order_unknown" not in rig.halts.kinds()


def test_a_lost_answer_is_looked_up_not_resent(rig):
    assigned(rig)
    rig.broker.stock_behavior = "lost"
    row = close(rig)
    assert len(rig.broker.stock_sent) == 1
    assert row.status == "working" and row.broker_order_id == "S1"
    assert "order_unknown" not in rig.halts.kinds()


def test_an_order_whose_fate_isnt_known_halts_and_blocks_a_retry(rig):
    assigned(rig)
    rig.broker.stock_behavior = "down"
    row = close(rig)
    assert row.status == "submitted"
    assert "order_unknown" in rig.halts.kinds()
    with pytest.raises(StockCloseRefused, match="still working"):
        close(rig)
    rig.later(minutes=6)
    rig.ex.sync()
    assert rig.ledger.stock_orders()[row.id].status == "cancelled"


def test_a_partial_fill_is_kept_up_to_date_and_counts_as_ours(rig):
    assigned(rig, 100)
    rig.broker.stock_behavior = "partial"
    row = close(rig)
    assert (row.status, row.filled_qty) == ("partial", 50)
    assert rig.ledger.expected_positions()["AAPL"] == 50
    r = rig.ex.reconcile()
    assert r.problems == [] and "unknown_orders" not in rig.halts.kinds()
    rig.broker.fill_stock(row.id, 100)
    rig.ex.reconcile()
    assert rig.ledger.stock_orders()[row.id].status == "filled"
    assert "AAPL" not in rig.ledger.expected_positions()


def test_a_halt_cancels_a_working_stock_order(rig):
    assigned(rig, 100)
    rig.broker.stock_behavior = "partial"
    row = close(rig)
    rig.ex.halt("stop", by="owner")
    assert "S1" in rig.broker.cancelled
    latest = rig.ledger.stock_orders()[row.id]
    assert (latest.status, latest.filled_qty) == ("cancelled", 50)


def test_a_fill_without_a_price_halts(rig):
    assigned(rig, 100)
    rig.broker.stock_behavior = "partial"
    row = close(rig)
    rig.broker.fill_stock(row.id, 100, price=None)
    rig.ex.sync()
    assert "unknown_fill" in rig.halts.kinds()
    assert rig.ledger.stock_orders()[row.id].filled_qty == 50


# --- the record -------------------------------------------------------------------------


def test_a_filled_row_must_be_complete():
    with pytest.raises(ValueError):
        StockOrder(id="S-2026-11-30-001", at=START, symbol="AAPL", side="sell", qty=100,
                   limit_price=D("19.80"), reference_price=D("20"), status="filled",
                   filled_qty=50, by="owner")  # fmt: skip


def test_a_record_that_goes_backwards_is_damaged(rig):
    base = dict(id="S-2026-11-30-001", at=START, symbol="AAPL", side="sell", qty=100,
                limit_price=D("19.80"), reference_price=D("20"), by="owner")  # fmt: skip
    rig.ledger.add_stock_order(StockOrder(**base, status="partial", filled_qty=60, avg_price=D(20)))
    rig.ledger.add_stock_order(StockOrder(**base, status="partial", filled_qty=40, avg_price=D(20)))
    with pytest.raises(LedgerError):
        rig.ledger.stock_orders()


# --- the command ------------------------------------------------------------------------


def test_the_command_refuses_an_agent_before_touching_the_broker(monkeypatch, capsys):
    from trader import trading_commands

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(trading_commands, "connect_trading", lambda c: pytest.fail("connected"))
    assert cli.main(["close-stock", "AAPL"]) == cli.EXIT_REFUSED
    assert "only the owner" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [["close-stock"], ["close-stock", "AAPL", "--qty", "0"], ["close-stock", "AAPL", "--qty", "x"],
     ["close-stock", "AAPL", "--limit", "-1"], ["close-stock", "aapl!"]],
)  # fmt: skip
def test_bad_close_stock_input_is_an_error(argv):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 2


@pytest.mark.parametrize(
    ("status", "filled", "halt", "code", "words"),
    [
        ("filled", 100, None, 0, "Sold all 100 shares at $19.95"),
        ("partial", 50, None, 0, "50 of 100 filled so far"),
        ("submitted", 0, "whether S-2026-11-30-001 reached the broker isn't known", 9,
         "Whether the order reached Alpaca isn't known"),
        ("submitted", 0, "S-2026-11-30-001: the quantity or price filled isn't known", 9,
         "Alpaca has the order, but what filled isn't clear"),
        ("cancelled", 50, None, 0, "Sold 50 of 100 shares before the order was cancelled"),
        ("rejected", 0, None, 8, "Not done: rejected"),
    ],
)  # fmt: skip
def test_what_the_command_tells_the_owner(
    tmp_path, monkeypatch, capsys, status, filled, halt, code, words
):
    from contextlib import contextmanager

    from trader import trading_commands

    row = StockOrder(id="S-2026-11-30-001", at=START, symbol="AAPL", side="sell", qty=100,
                     limit_price=D("19.80"), reference_price=D("20.00"), status=status,
                     filled_qty=filled, avg_price=D("19.95") if filled else None, by="owner")  # fmt: skip

    class Ex:
        def close_stock(self, symbol, qty, limit):
            return row

    @contextmanager
    def fake(config, state, companies):
        yield Ex()

    for name in ("CLAUDECODE", "CLAUDE_CODE_REMOTE", "TRADER_ROLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(trading_commands, "_executor", fake)
    monkeypatch.setattr(cli, "STATE", tmp_path)
    if halt:
        Halts(tmp_path).set("order_unknown", halt, by="executor", at=START)
    assert cli.main(["close-stock", "AAPL"]) == code
    out = capsys.readouterr().out
    assert "an order to sell 100 AAPL, limit $19.80 (last trade $20.00)" in out
    assert words in out


def test_a_damaged_stock_record_doesnt_stop_a_halt_cancelling_option_entries(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.behavior = "wait"  # the option order stays working
    rig.ex.execute()
    (rig.state / "stock_orders.jsonl").write_text("<<<<<<< damaged\n", encoding="utf-8")
    with pytest.raises(LedgerError):
        rig.ex.halt("stop", by="owner")
    assert rig.broker.cancelled == ["B1"]  # the option entry was still cancelled
    assert "stop" in rig.halts.active()
