"""Proposals, orders, fills, halts and reconciling, against a pretend broker."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trader.brokers.base import BrokerError, OrderRejected
from trader.config import load_config
from trader.data.company import CompanyFacts
from trader.execution.executor import Executor, ProposalError
from trader.execution.halts import Halts, NotOwner
from trader.ledger.lock import LockHeld, state_lock
from trader.ledger.store import Ledger, LedgerError, occ_symbol
from trader.models import (
    Account,
    BrokerOrder,
    Clock,
    Contract,
    Event,
    Leg,
    LegFill,
    Position,
    Quote,
    State,
)  # fmt: skip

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
START = datetime(2026, 11, 30, 15, 30, tzinfo=UTC)  # Monday, 10:30 in New York
EXPIRY = date(2026, 12, 31)
CALL50 = "AAPL261231C00050000"
CALL55 = "AAPL261231C00055000"


class FakeBroker:
    def __init__(self):
        self.now = START
        self.is_open = True
        self.equity = D(10000)
        self.quotes = {"50": ("1.95", "2.00"), "55": ("0.95", "1.00")}
        self.behavior = "fill"
        self.sent, self.orders, self.held, self.acts, self.cancelled = [], {}, {}, [], []
        self.previous_close = None
        self.closes = {}
        self.looked_since = []
        self.stray_orders = []
        self.ex_dates = []

    # reading
    def clock(self):
        later = self.now + timedelta(hours=5)
        return Clock(at=self.now, is_open=self.is_open, next_open=later, next_close=later)

    def account(self):
        return Account(kind="paper", equity=self.equity, cash=self.equity,
                       options_buying_power=self.equity, options_level=3, can_trade=True,
                       previous_close=self.previous_close)  # fmt: skip

    def positions(self):
        return [
            Position(symbol=s, underlying="AAPL", asset="stock" if len(s) < 6 else "option", qty=q, avg_price=D(1))
            for s, q in self.held.items() if q
        ]  # fmt: skip

    def average_volume(self, symbol):
        return 5_000_000

    def last_trades(self, symbols):
        from trader.models import Trade

        return {s: Trade(symbol=s, price=D(20), at=self.now) for s in symbols}

    def equity_closes(self, first, last):
        return {d: v for d, v in self.closes.items() if first <= d <= last}

    def chain(self, underlying, first, last):
        return [
            Contract(
                symbol=f"{underlying}261231C{int(k) * 1000:08d}", underlying=underlying, type="call",
                strike=D(k), expiry=EXPIRY, open_interest=5000, volume=500,
                quote=Quote(symbol="X", bid=D(b), ask=D(a), at=self.now),
                implied_volatility=None, delta=None,
            )
            for k, (b, a) in self.quotes.items()
        ]  # fmt: skip

    def trading_days(self, first, last):
        n = (last - first).days + 1
        days = [first + timedelta(days=i) for i in range(n)]
        return [d for d in days if d.weekday() < 5 and d != date(2026, 12, 25)]

    def ex_dividends(self, symbol, first, last):
        return [d for d in self.ex_dates if first <= d <= last]

    # trading
    def submit(self, ticket):
        self.sent.append(ticket)
        if self.behavior == "down":
            raise BrokerError("couldn't reach Alpaca")
        if self.behavior == "refuse":
            raise OrderRejected("insufficient buying power")
        order = self._order(ticket, "working", 0)
        self.orders[ticket.client_order_id] = (ticket, order)
        if self.behavior == "lost":  # accepted, but the answer never arrived
            raise BrokerError("couldn't reach Alpaca")
        if self.behavior == "twice":  # accepted, then a repeat was refused as a duplicate
            raise OrderRejected("client_order_id must be unique")
        if self.behavior == "fill":
            self.fill(ticket.client_order_id, ticket.qty)
        elif self.behavior == "reject":
            self.orders[ticket.client_order_id] = (ticket, self._order(ticket, "rejected", 0))
        return self.orders[ticket.client_order_id][1]

    def _order(self, ticket, status, filled):
        legs = [
            LegFill(
                symbol=x.symbol, side=x.side, qty=filled,
                avg_price=(D("1.98") if "50000" in x.symbol else D("0.97")) if filled else None,
            )
            for x in ticket.legs
        ]  # fmt: skip
        return BrokerOrder(client_order_id=ticket.client_order_id, broker_order_id="B1",
                           status=status, legs=legs)  # fmt: skip

    def fill(self, cid, qty, status=None):
        ticket, before = self.orders[cid]
        already = before.legs[0].qty
        for x in ticket.legs:
            change = (qty - already) * (1 if x.side == "buy" else -1)
            self.held[x.symbol] = self.held.get(x.symbol, 0) + change
        status = status or ("filled" if qty == ticket.qty else "partial")
        self.orders[cid] = (ticket, self._order(ticket, status, qty))

    def end(self, cid, status):
        ticket, before = self.orders[cid]
        self.orders[cid] = (ticket, before.model_copy(update={"status": status}))

    def find_order(self, cid):
        return self.orders[cid][1] if cid in self.orders else None

    def cancel(self, broker_order_id):
        self.cancelled.append(broker_order_id)
        for cid in list(self.orders):
            if self.orders[cid][1].status in ("working", "partial"):
                self.end(cid, "cancelled")

    def activities(self, since):
        self.looked_since.append(since)
        return self.acts

    def open_orders(self):
        working = [o for _, o in self.orders.values() if o.status in ("working", "partial")]
        return working + self.stray_orders


class Companies:
    def facts(self, symbol):
        return CompanyFacts(symbol=symbol, next_earnings=date(2027, 1, 27))


class Rig:
    """Everything needed to run the pipeline in an empty state folder."""

    def __init__(self, state, config=CONFIG):
        self.state, self.config = state, config
        self.broker = FakeBroker()
        self.ledger, self.halts = Ledger(state), Halts(state)

    @property
    def ex(self):
        return Executor(
            self.config, self.broker, Companies(), self.ledger, self.halts,
            now=lambda: self.broker.now, sleep=lambda s: None, polls=2,
        )  # fmt: skip

    def write(self, pid="P-2026-11-30-001", **changes):
        data = {
            "id": pid, "created_at": self.broker.now.isoformat(), "action": "open",
            "strategy": "long_call", "underlying": "AAPL",
            "legs": [{"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 1}],
            "limit_price": 2.00, "thesis": "t",
            "expected": {"direction": "up", "move_pct": 4, "by": "2026-12-10"},
            "invalidation": "i",
            "exit_plan": {"take_profit": "a", "stop": "b", "time_stop": "2026-12-11"},
            "confidence": "low", "sources": ["s"],
            "plain_summary": {"max_loss_usd": 200, "max_gain_usd": None, "breakeven": 52, "needs": "n"},
        }  # fmt: skip
        data.update(changes)
        path = self.state / "proposals" / f"{pid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return pid

    def spread(self, pid="P-2026-11-30-001", **changes):
        legs = [
            {"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 1},
            {"side": "sell", "type": "call", "strike": 55, "expiry": "2026-12-31", "qty": 1},
        ]
        base = dict(
            strategy="debit_spread", legs=legs, limit_price=1.05,
            plain_summary={"max_loss_usd": 105, "max_gain_usd": 395, "breakeven": 51.05, "needs": "n"},
        )  # fmt: skip
        return self.write(pid, **{**base, **changes})

    def close(self, pid="P-2026-12-01-001", of="P-2026-11-30-001", **changes):
        legs = [{"side": "sell", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 1}]
        return self.write(pid, **{**dict(action="close", closes=of, legs=legs, limit_price=1.95), **changes})  # fmt: skip

    def later(self, **delta):
        self.broker.now += timedelta(**delta)

    def state_of(self, pid="P-2026-11-30-001"):
        return self.ledger.states().get(pid)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "state")


def opened(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.FILLED
    return pid


# --- the whole path ---------------------------------------------------------------------


def test_a_proposal_becomes_a_filled_order(rig):
    pid = rig.write()
    assert rig.ex.propose(pid).allowed
    assert rig.state_of() is State.VALIDATED
    assert rig.broker.sent == []  # proposing never sends anything
    rig.ex.execute()
    assert [r.to_state for r in rig.ledger.history(pid)] == [
        State.VALIDATED, State.APPROVED, State.SUBMITTED, State.FILLED,
    ]  # fmt: skip
    (ticket,) = rig.broker.sent
    assert (ticket.client_order_id, ticket.qty, ticket.limit_price) == (pid, 1, D("2"))
    assert [(x.symbol, x.side, x.opening) for x in ticket.legs] == [(CALL50, "buy", True)]


def test_the_fill_keeps_the_broker_price_and_a_pessimistic_one(rig):
    opened(rig)
    (f,) = rig.ledger.fills()
    assert (f.symbol, f.side, f.qty) == (CALL50, "buy", 1)
    assert f.price == D("1.98")  # what the broker said
    assert f.pessimistic_price == D("2.00")  # the ask when it was sent


def test_a_spread_is_sent_as_one_order(rig):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    (ticket,) = rig.broker.sent
    assert ticket.limit_price == D("1.05")  # positive: we pay
    assert {(f.symbol, f.side): f.pessimistic_price for f in rig.ledger.fills()} == {
        (CALL50, "buy"): D("2.00"), (CALL55, "sell"): D("0.95"),
    }  # fmt: skip


def test_a_credit_is_sent_as_a_negative_price(rig):
    rig.broker.quotes = {"50": ("1.95", "2.00"), "55": ("0.95", "0.99")}
    legs = [
        {"side": "sell", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 1},
        {"side": "buy", "type": "call", "strike": 55, "expiry": "2026-12-31", "qty": 1},
    ]
    pid = rig.write(
        strategy="credit_spread", legs=legs, limit_price=0.96,
        plain_summary={"max_loss_usd": 404, "max_gain_usd": 96, "breakeven": 50.96, "needs": "n"},
    )  # fmt: skip
    v = rig.ex.propose(pid)
    assert set(v.failures) == {"max_loss_per_trade"}  # $404 is over $400: rejected
    rig.broker.quotes = {"50": ("2.05", "2.10"), "55": ("0.95", "0.99")}
    pid = rig.write(
        "P-2026-11-30-002", strategy="credit_spread", legs=legs, limit_price=1.06,
        plain_summary={"max_loss_usd": 394, "max_gain_usd": 106, "breakeven": 51.06, "needs": "n"},
    )  # fmt: skip
    assert rig.ex.propose(pid).failures == {}
    rig.ex.execute()
    assert rig.broker.sent[-1].limit_price == D("-1.06")  # negative: we receive


def test_closing_a_trade(rig):
    pid = opened(rig)
    assert len(rig.ledger.open_trades()) == 1
    rig.later(days=1)
    cid = rig.close()
    assert rig.ex.propose(cid).failures == {}
    rig.ex.execute()
    assert rig.state_of(cid) is State.FILLED
    assert rig.broker.sent[-1].legs[0].opening is False
    assert rig.broker.sent[-1].limit_price == D("-1.95")  # negative: we receive
    assert rig.ledger.open_trades() == []
    assert rig.ledger.expected_positions() == {}
    assert rig.state_of(pid) is State.FILLED


def test_executing_twice_sends_once(rig):
    opened(rig)
    rig.ex.execute()
    rig.ex.execute()
    assert len(rig.broker.sent) == 1
    assert len(rig.ledger.fills()) == 1


# --- proposals that must not go through -------------------------------------------------


def test_a_bad_proposal_is_rejected_with_the_reason(rig):
    pid = rig.write(limit_price=5.00)
    v = rig.ex.propose(pid)
    assert not v.allowed
    assert rig.state_of() is State.REJECTED
    assert "max_loss_per_trade" in rig.ledger.history(pid)[-1].reason
    rig.ex.execute()
    assert rig.broker.sent == []


def test_the_same_proposal_cannot_be_used_twice(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    with pytest.raises(ProposalError, match="already"):
        rig.ex.propose(pid)


@pytest.mark.parametrize("pid", ["nope", "../../config/settings", "P-2026-11-30-009"])
def test_a_missing_or_odd_proposal_is_an_error(rig, pid):
    with pytest.raises((ProposalError, LedgerError)):
        rig.ex.propose(pid)


@pytest.mark.parametrize("change", [{"surprise": 1}, {"thesis": ""}, {"id": "P-2026-11-30-777"}])
def test_a_malformed_proposal_is_an_error(rig, change):
    pid = rig.write(**change)
    with pytest.raises(LedgerError):
        rig.ex.propose("P-2026-11-30-001")
    assert rig.state_of(pid) is None


def test_a_file_changed_after_checking_is_refused(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.write(pid, thesis="something else")
    rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of() is State.EXPIRED
    assert "changed" in rig.ledger.history(pid)[-1].reason


def test_a_price_that_moved_is_not_chased(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.quotes["50"] = ("2.10", "2.15")
    rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of() is State.EXPIRED
    assert "price_current" in rig.ledger.history(pid)[-1].reason


def test_an_old_proposal_expires(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.later(minutes=61)
    rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of(pid) is State.EXPIRED


def test_nothing_is_sent_when_the_market_is_closed(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.is_open = False
    rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of(pid) is State.EXPIRED


def test_several_proposals_share_the_limits(rig):
    """Each is checked again after the one before it is sent."""
    ids = [rig.write(f"P-2026-11-30-00{i}") for i in range(1, 5)]
    for pid in ids:
        rig.ex.propose(pid)
    rig.ex.execute()
    assert len(rig.broker.sent) == 3  # three new trades a day
    assert rig.state_of(ids[3]) is State.EXPIRED


# --- approvals --------------------------------------------------------------------------


@pytest.fixture
def careful(tmp_path):
    approval = CONFIG.settings.approval.model_copy(update={"required": True})
    settings = CONFIG.settings.model_copy(update={"approval": approval})
    return Rig(tmp_path / "state", CONFIG.model_copy(update={"settings": settings}))


def test_nothing_is_sent_without_approval(careful):
    pid = careful.write()
    careful.ex.propose(pid)
    assert careful.state_of() is State.AWAITING_APPROVAL
    careful.ex.execute()
    assert careful.broker.sent == []


def test_an_approved_trade_is_sent(careful):
    pid = careful.write()
    careful.ex.propose(pid)
    careful.ex.approve(pid, by="owner")
    record = json.loads((careful.state / "approvals" / f"{pid}.json").read_text())
    assert (record["decision"], record["by"]) == ("approved", "owner")
    careful.ex.execute()
    assert len(careful.broker.sent) == 1


def test_a_declined_trade_is_not_sent(careful):
    pid = careful.write()
    careful.ex.propose(pid)
    careful.ex.decline(pid, by="owner")
    careful.ex.execute()
    assert careful.broker.sent == []
    assert careful.state_of() is State.DECLINED


def test_approval_comes_too_late(careful):
    pid = careful.write()
    careful.ex.propose(pid)
    careful.later(minutes=61)
    with pytest.raises(ProposalError, match="expired"):
        careful.ex.approve(pid, by="owner")
    assert careful.state_of() is State.EXPIRED


@pytest.mark.parametrize("decision", ["approve", "decline"])
def test_only_waiting_proposals_can_be_decided(rig, decision):
    pid = rig.write()
    rig.ex.propose(pid)  # validated, but approval isn't required
    with pytest.raises(ProposalError):
        getattr(rig.ex, decision)(pid, by="owner")


def test_turning_approval_on_stops_trades_approved_by_default(rig):
    """A trade waved through while approval was off must not slip out after it's on."""
    pid = rig.write()
    rig.ex.propose(pid)
    approval = CONFIG.settings.approval.model_copy(update={"required": True})
    settings = CONFIG.settings.model_copy(update={"approval": approval})
    rig.config = CONFIG.model_copy(update={"settings": settings})
    rig.ex.execute()
    assert rig.broker.sent == []


def test_approval_by_pull_request_is_not_taken_from_a_command(careful):
    approval = careful.config.settings.approval.model_copy(update={"mode": "github_pr"})
    settings = careful.config.settings.model_copy(update={"approval": approval})
    careful.config = careful.config.model_copy(update={"settings": settings})
    pid = careful.write()
    careful.ex.propose(pid)
    with pytest.raises(ProposalError, match="pull request"):
        careful.ex.approve(pid, by="owner")


# --- orders that don't simply fill ------------------------------------------------------


def test_a_rejected_order(rig):
    rig.broker.behavior = "reject"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.REJECTED
    assert rig.ledger.fills() == []


def test_a_refused_order_is_rejected_without_halting(rig):
    rig.broker.behavior = "refuse"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.REJECTED
    assert "buying power" in rig.ledger.history(pid)[-1].reason
    assert rig.halts.active() is None


def test_a_refusal_is_not_believed_if_the_order_is_there(rig):
    rig.broker.behavior = "twice"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.SUBMITTED
    assert len(rig.broker.sent) == 1


def test_an_order_that_fills_later(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.SUBMITTED
    assert len(rig.ledger.working_trades()) == 1
    rig.broker.fill(pid, 1)
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.FILLED
    assert rig.ledger.working_trades() == []


def test_a_partial_fill_then_the_rest(rig):
    rig.broker.behavior = "work"
    legs = [{"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 2}]
    pid = rig.write(legs=legs, plain_summary={"max_loss_usd": 400, "max_gain_usd": None, "breakeven": 52, "needs": "n"})  # fmt: skip
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.fill(pid, 1)
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.PARTIALLY_FILLED
    rig.ex.reconcile()  # nothing new: no duplicate fill
    assert [f.qty for f in rig.ledger.fills()] == [1]
    rig.broker.fill(pid, 2)
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.FILLED
    assert [f.qty for f in rig.ledger.fills()] == [1, 1]
    assert rig.halts.active() is None


def test_a_partial_fill_then_cancelled_keeps_what_filled(rig):
    rig.broker.behavior = "work"
    legs = [{"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 2}]
    pid = rig.write(legs=legs, plain_summary={"max_loss_usd": 400, "max_gain_usd": None, "breakeven": 52, "needs": "n"})  # fmt: skip
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.fill(pid, 1)
    rig.broker.end(pid, "cancelled")
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.CANCELLED
    (t,) = rig.ledger.open_trades()
    assert t.legs[0].qty == 1
    assert rig.halts.active() is None


def test_an_order_not_filled_by_the_close_is_cancelled(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.end(pid, "cancelled")
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.CANCELLED
    assert rig.ledger.open_trades() == []


def test_a_lost_answer_does_not_send_the_order_again(rig):
    rig.broker.behavior = "lost"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.SUBMITTED  # found at the broker
    rig.broker.fill(pid, 1)
    rig.ex.execute()
    assert rig.state_of(pid) is State.FILLED
    assert len(rig.broker.sent) == 1


def test_an_order_that_may_never_have_arrived_halts_trading(rig):
    rig.broker.behavior = "down"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    assert rig.state_of(pid) is State.SUBMITTED
    assert "isn't known" in rig.halts.active()
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.SUBMITTED  # too soon to give up
    rig.later(minutes=6)
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.CANCELLED
    assert len(rig.broker.sent) == 1
    assert rig.halts.active()  # still the owner's call


def test_a_crash_after_recording_but_before_sending_is_recovered(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.submit = lambda ticket: (_ for _ in ()).throw(KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        rig.ex.execute()
    assert rig.state_of(pid) is State.SUBMITTED
    rig.later(minutes=6)
    rig.ex.reconcile()
    assert rig.state_of(pid) is State.CANCELLED


def test_a_filled_order_without_a_price_halts(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    ticket, order = rig.broker.orders[pid]
    blank = [LegFill(symbol=x.symbol, side=x.side, qty=1, avg_price=None) for x in ticket.legs]
    rig.broker.orders[pid] = (ticket, order.model_copy(update={"status": "filled", "legs": blank}))
    rig.ex.reconcile()
    assert "price" in rig.halts.active()
    assert rig.ledger.fills() == []


# --- reconciling ------------------------------------------------------------------------


def test_matching_records_are_fine(rig):
    opened(rig)
    r = rig.ex.reconcile()
    assert r.problems == []
    assert rig.halts.active() is None


@pytest.mark.parametrize(
    "held", [{}, {CALL50: 2}, {CALL50: -1}, {CALL50: 1, CALL55: -1}, {CALL50: 1, "AAPL": 100}]
)
def test_any_mismatch_halts(rig, held):
    opened(rig)
    rig.broker.held = held
    r = rig.ex.reconcile()
    assert r.problems
    assert "don't match" in rig.halts.active()


def test_a_position_we_never_opened_halts(rig):
    rig.broker.held = {CALL50: 1}
    rig.ex.reconcile()
    assert "don't match" in rig.halts.active()


def test_a_mismatch_stops_trading_before_anything_is_sent(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.held = {CALL55: 1}
    rig.ex.execute()
    assert rig.broker.sent == []


def test_a_broker_failure_stops_everything_and_changes_nothing(rig):
    pid = rig.write()
    rig.ex.propose(pid)

    def broken():
        raise BrokerError("down")

    rig.broker.positions = broken
    with pytest.raises(BrokerError):
        rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of(pid) is State.VALIDATED


def event(kind, symbol=CALL50, qty=-1, eid="e1"):
    # Alpaca dates these by day, after the fills they follow.
    return Event(id=eid, at=START + timedelta(days=1), kind=kind, symbol=symbol, qty=qty)


def test_expiration_removes_the_position(rig):
    opened(rig)
    rig.broker.held = {}
    rig.broker.acts = [event("expiration")]
    r = rig.ex.reconcile()
    assert r.problems == []
    assert rig.ledger.open_trades() == []
    assert rig.halts.active() is None
    rig.ex.reconcile()  # the same event isn't counted twice
    assert len(rig.ledger.events()) == 1


def test_assignment_is_recorded_and_halts(rig):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.held = {CALL50: 1, "AAPL": -100}
    rig.broker.acts = [
        event("assignment", CALL55, 1, "a1"),
        event("stock_trade", "AAPL", -100, "a2"),
    ]
    r = rig.ex.reconcile()
    assert r.problems == []  # the records agree
    assert "assign" in rig.halts.active()  # but a person has to look
    assert rig.ledger.expected_positions() == {CALL50: 1, "AAPL": -100}


# --- equity and losses ------------------------------------------------------------------


def test_the_high_water_mark_only_rises(rig):
    for equity in (10000, 10600, 10200):
        rig.broker.equity = D(equity)
        rig.ex.reconcile()
    assert rig.ledger.high_water_mark() == 10600
    assert rig.halts.active() is None


def test_a_ten_percent_drop_halts_until_the_owner_resumes(rig):
    rig.broker.equity = D(10600)
    rig.ex.reconcile()
    rig.broker.equity = D(9540)
    rig.ex.reconcile()
    assert "10%" in rig.halts.active() or "high" in rig.halts.active()
    rig.broker.equity = D(10600)
    rig.ex.reconcile()
    assert rig.halts.active()  # recovering doesn't clear it


def test_just_under_ten_percent_does_not_halt(rig):
    rig.broker.equity = D(10000)
    rig.ex.reconcile()
    rig.broker.equity = D("9000.01")
    rig.ex.reconcile()
    assert rig.halts.active() is None


def test_day_and_week_starts(rig):
    led = rig.ledger
    for day, equity in ((27, 10500), (30, 10400)):  # Friday, Monday
        led.add_snapshot(datetime(2026, 11, day, 20, tzinfo=UTC), D(equity), D(0))
    led.add_snapshot(datetime(2026, 12, 1, 15, tzinfo=UTC), D(10300), D(0))
    today = date(2026, 12, 1)
    assert led.day_start_equity(today) == 10400
    assert led.week_start_equity(today) == 10500


def test_the_first_ever_snapshot_starts_the_day_and_week(rig):
    assert rig.ledger.day_start_equity(date(2026, 11, 30)) is None
    rig.ledger.add_snapshot(START, D(10000), D(0))
    assert rig.ledger.day_start_equity(date(2026, 11, 30)) == 10000
    assert rig.ledger.week_start_equity(date(2026, 11, 30)) == 10000


def test_a_daily_loss_blocks_new_trades_but_not_closing(rig):
    opened(rig)
    rig.later(days=1)
    rig.ex.reconcile()
    rig.broker.equity = D(9600)  # 4% down on the day
    v = rig.ex.propose(rig.write("P-2026-12-01-002"))
    assert set(v.failures) == {"daily_loss"}
    assert rig.ex.propose(rig.close()).failures == {}


# --- halts ------------------------------------------------------------------------------


def test_halting_cancels_waiting_orders(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.ex.halt("testing", by="owner")
    assert rig.broker.cancelled == ["B1"]
    assert rig.state_of(pid) is State.CANCELLED
    assert rig.halts.active() == "testing"


def test_a_halt_is_set_even_if_the_broker_is_down(rig):
    def broken(*_):
        raise BrokerError("down")

    rig.broker.find_order = rig.broker.cancel = broken
    rig.broker.behavior = "work"
    rig.ledger.move("P-2026-11-30-001", State.VALIDATED, by="t", at=START)
    rig.ledger.move("P-2026-11-30-001", State.APPROVED, by="t", at=START)
    rig.ledger.move("P-2026-11-30-001", State.SUBMITTED, by="t", at=START)
    with pytest.raises(BrokerError):
        rig.ex.halt("testing", by="owner")
    assert rig.halts.active() == "testing"


def test_nothing_is_sent_while_halted(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.halts.set("manual", "stop", by="owner", at=START)
    rig.ex.execute()
    assert rig.broker.sent == []


def test_a_halted_run_leaves_proposals_untouched(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.halts.set("manual", "stop", by="owner", at=START)
    result = rig.ex.execute()
    assert result.halted == "stop"
    assert result.outcomes == []
    assert rig.state_of(pid) is State.VALIDATED


def test_a_proposal_made_while_halted_is_rejected(rig):
    rig.halts.set("manual", "stop", by="owner", at=START)
    assert "no_halt" in rig.ex.propose(rig.write()).failures


@pytest.mark.parametrize("text", ["", "{}", "not json", '{"reasons": 5}', '{"reasons": []}'])
def test_any_halt_file_halts(rig, text):
    rig.state.mkdir(parents=True, exist_ok=True)
    (rig.state / "halt.json").write_text(text)
    assert rig.halts.active()


def test_halt_reasons_add_up_without_repeating(rig):
    for reason in ("one", "two", "one"):
        rig.halts.set("manual", reason, by="owner", at=START)
    assert rig.halts.active() == "one; two"


@pytest.mark.parametrize(
    "env",
    [{"CLAUDECODE": "1"}, {"CLAUDE_CODE_REMOTE": "true"}, {"TRADER_ROLE": "trader"},
     {"CLAUDECODE": ""}],  # blanking the marker doesn't get past
)  # fmt: skip
def test_an_agent_cannot_resume(rig, env):
    rig.halts.set("manual", "stop", by="owner", at=START)
    with pytest.raises(NotOwner):
        rig.halts.resume(at=START, env=env)
    assert rig.halts.active() == "stop"


def test_the_owner_can_resume_and_it_is_logged(rig):
    rig.halts.set("manual", "stop", by="owner", at=START)
    assert rig.halts.resume(at=START, env={}) == "stop"
    assert rig.halts.active() is None
    assert rig.halts.resume(at=START, env={}) is None
    log = (rig.state / "halts.jsonl").read_text().splitlines()
    assert [json.loads(x)["event"] for x in log] == ["halted", "resumed"]


def test_resetting_the_high_water_mark(rig):
    rig.ledger.add_snapshot(START, D(10000), D(0))
    rig.ledger.add_snapshot(START, D(8900), D(0))
    assert rig.ledger.high_water_mark() == 10000
    rig.ledger.add_snapshot(START, D(8900), D(0), reset_high=True)
    assert rig.ledger.high_water_mark() == 8900


# --- the record itself ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["orders.jsonl", "fills.jsonl", "equity.jsonl", "events.jsonl"])
def test_a_damaged_record_stops_everything(rig, name):
    opened(rig)
    with (rig.state / name).open("a") as f:
        f.write("not a record\n")
    with pytest.raises(LedgerError, match=name):
        rig.ex.reconcile()


def test_a_line_removed_from_the_record_is_noticed(rig):
    opened(rig)
    path = rig.state / "orders.jsonl"
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:1] + lines[2:]) + "\n")
    with pytest.raises(LedgerError, match="doesn't follow"):
        rig.ledger.orders()


def test_impossible_steps_are_refused(rig):
    with pytest.raises(LedgerError):
        rig.ledger.move("P-2026-11-30-001", State.SUBMITTED, by="t", at=START)
    assert not (rig.state / "orders.jsonl").exists()


def test_open_trades_know_what_they_can_still_lose(rig):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    (t,) = rig.ledger.open_trades()
    assert t.max_loss == D("101")  # filled at 1.98 - 0.97
    assert (t.id, t.underlying, len(t.legs)) == (pid, "AAPL", 2)


def test_only_one_run_at_a_time(tmp_path):
    with state_lock(tmp_path):
        with pytest.raises(LockHeld), state_lock(tmp_path):
            pass
    with state_lock(tmp_path):  # released afterwards
        pass


def test_the_lock_is_released_after_a_crash(tmp_path):
    with pytest.raises(RuntimeError), state_lock(tmp_path):
        raise RuntimeError
    with state_lock(tmp_path):
        pass


@pytest.mark.parametrize(
    ("strike", "expected"), [("50", CALL50), ("52.5", "AAPL261231C00052500"), ("1400", "AAPL261231C01400000")]
)  # fmt: skip
def test_option_symbols(strike, expected):
    leg = Leg(side="buy", type="call", strike=D(strike), expiry=EXPIRY, qty=1)
    assert occ_symbol("AAPL", leg) == expected


def test_an_impossible_strike_is_an_error():
    leg = Leg(side="buy", type="call", strike=D("50.00001"), expiry=EXPIRY, qty=1)
    with pytest.raises(LedgerError):
        occ_symbol("AAPL", leg)


# --- found by the Codex review, 2026-11-25 ----------------------------------------------


def test_a_proposal_edited_after_it_filled_stops_everything(rig):
    pid = opened(rig)
    legs = [{"side": "buy", "type": "call", "strike": 55, "expiry": "2026-12-31", "qty": 1}]
    rig.write(pid, legs=legs)
    with pytest.raises(LedgerError, match="changed"):
        rig.ledger.open_trades()
    with pytest.raises(LedgerError, match="changed"):  # anything that weighs risk stops
        rig.ex.propose(rig.write("P-2026-11-30-002"))


def test_an_uncovered_leg_left_behind_has_no_loss_limit(rig):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.held = {CALL55: -1}
    rig.broker.acts = [event("expiration", CALL50, -1)]
    rig.ex.reconcile()
    (t,) = rig.ledger.open_trades()
    assert t.max_loss == D("Infinity")


def test_two_closes_cannot_spend_the_same_contracts(rig):
    opened(rig)
    rig.later(days=1)
    assert rig.ex.propose(rig.close()).allowed
    second = rig.close("P-2026-12-01-002")
    assert "closes_a_trade" in rig.ex.propose(second).failures


def test_closing_more_than_was_opened_is_noticed(rig):
    pid = opened(rig)
    cid = rig.close()
    rig.ledger.move(
        cid, State.VALIDATED, by="t", at=START, proposal_hash=rig.ledger.load_proposal(cid)[1]
    )
    from trader.models import Fill

    rig.ledger.add_fill(Fill(proposal_id=cid, broker_order_id="B2", at=START, symbol=CALL50,
                             side="sell", qty=2, price=D(2), pessimistic_price=D(2)))  # fmt: skip
    with pytest.raises(LedgerError, match="more"):
        rig.ledger.open_trades()
    assert pid


def test_a_filled_spread_missing_a_leg_halts(rig):
    rig.broker.behavior = "work"
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    ticket, order = rig.broker.orders[pid]
    legs = [
        LegFill(symbol=CALL50, side="buy", qty=1, avg_price=D("1.98")),
        LegFill(symbol=CALL55, side="sell", qty=0, avg_price=None),
    ]
    rig.broker.orders[pid] = (ticket, order.model_copy(update={"status": "filled", "legs": legs}))
    rig.ex.reconcile()
    assert "don't match the proposal" in rig.halts.active()
    assert rig.ledger.fills() == []
    assert rig.state_of(pid) is State.SUBMITTED


def test_checks_that_go_stale_before_sending_expire(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    fetch = rig.broker.chain

    def slow(*a):
        found = fetch(*a)
        rig.broker.now += timedelta(seconds=61)  # the quotes age while the rest is gathered
        return found

    rig.broker.chain = slow
    rig.ex.execute()
    assert rig.broker.sent == []
    assert rig.state_of(pid) is State.EXPIRED


def test_nothing_is_sent_in_the_last_minutes_before_the_close(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    rig.broker.clock = lambda: Clock(
        at=rig.broker.now, is_open=True, next_open=rig.broker.now,
        next_close=rig.broker.now + timedelta(minutes=4),
    )  # fmt: skip
    rig.ex.execute()
    assert rig.broker.sent == []
    assert "close" in rig.ledger.history(pid)[-1].reason


def test_a_halt_set_while_checking_stops_the_send(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    fetch = rig.broker.chain

    def halting(*a):
        rig.halts.set("manual", "stop now", by="owner", at=START)
        return fetch(*a)

    rig.broker.chain = halting
    rig.ex.execute()
    assert rig.broker.sent == []


def test_automatic_halts_cancel_waiting_entries(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.held = {CALL55: 1}
    rig.ex.reconcile()
    assert rig.halts.active()
    assert rig.broker.cancelled == ["B1"]
    assert rig.state_of(pid) is State.CANCELLED


def test_assignment_halts_even_if_recording_it_fails(rig, monkeypatch):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.acts = [event("assignment", CALL55, 1, "a1")]

    def broken(e):
        raise OSError("disk full")

    monkeypatch.setattr(rig.ledger, "add_event", broken)
    with pytest.raises(OSError):
        rig.ex.reconcile()
    assert "assign" in rig.halts.active()


def test_fills_and_events_are_applied_in_order(rig):
    from trader.models import Fill

    def fill(side, day):
        return Fill(proposal_id="P-2026-11-30-001", broker_order_id="B", symbol=CALL55, side=side,
                    qty=1, price=D(1), pessimistic_price=D(1),
                    at=datetime(2026, 12, day, 15, tzinfo=UTC))  # fmt: skip

    rig.ledger.add_fill(fill("sell", 1))
    rig.ledger.add_fill(fill("buy", 3))
    rig.ledger.add_event(Event(id="a", at=datetime(2026, 12, 2, 5, tzinfo=UTC), kind="assignment",
                               symbol=CALL55, qty=1))  # fmt: skip
    assert rig.ledger.expected_positions() == {CALL55: 1}


def test_a_loss_since_the_last_close_counts_even_without_a_snapshot_then(rig):
    led = rig.ledger
    led.add_snapshot(datetime(2026, 12, 1, 15, tzinfo=UTC), D(2400), D(0))  # Tuesday morning
    led.add_snapshot(datetime(2026, 12, 2, 15, tzinfo=UTC), D(2420), D(0), previous_close=D(2500))
    assert led.day_start_equity(date(2026, 12, 2)) == 2500
    assert led.week_start_equity(date(2026, 12, 2)) == 2500


def test_a_partly_filled_entry_counts_once(rig):
    rig.broker.behavior = "work"
    legs = [{"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 2}]
    pid = rig.write(legs=legs, plain_summary={"max_loss_usd": 400, "max_gain_usd": None, "breakeven": 52, "needs": "n"})  # fmt: skip
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.fill(pid, 1)
    rig.ex.reconcile()
    (held,) = rig.ledger.open_trades()
    (waiting,) = rig.ledger.working_trades()
    assert held.max_loss == D("198")
    assert waiting.max_loss == D("200")  # only the half still waiting
    assert waiting.counts_as_position is False


def test_an_order_at_the_broker_we_dont_know_about_halts(rig):
    from trader.models import BrokerOrder

    rig.broker.stray_orders = [
        BrokerOrder(client_order_id="someone-else", broker_order_id="X", status="working", legs=[])
    ]
    rig.ex.reconcile()
    assert "don't know about" in rig.halts.active()


def test_activity_is_looked_up_from_a_week_before_the_first_fill(rig):
    opened(rig)
    rig.ex.reconcile()
    assert rig.broker.looked_since[-1] == date(2026, 11, 23)


def test_an_unrecognized_option_event_halts(rig):
    opened(rig)
    rig.broker.acts = [event("unknown", CALL50, 1, "c1")]
    rig.ex.reconcile()
    assert "recognize" in rig.halts.active()


# --- found by Codex's second look, 2026-11-25 -------------------------------------------


def test_a_halt_raised_during_the_last_checks_stops_the_send(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    calls = []
    real = rig.broker.clock

    def clock():
        calls.append(1)
        if len(calls) >= 2:  # the second look: the one right before sending
            rig.halts.set("manual", "stop", by="owner", at=START)
        return real()

    rig.broker.clock = clock
    rig.ex.execute()
    assert rig.broker.sent == []


def test_the_closing_cutoff_uses_the_time_after_asking_the_clock(rig):
    pid = rig.write()
    rig.ex.propose(pid)
    close_at = rig.broker.now + timedelta(minutes=7)  # the cutoff is 2 minutes from now
    calls = []

    def slow_clock():
        calls.append(1)
        if len(calls) == 2:  # only the last look is slow
            rig.broker.now += timedelta(minutes=3)
        return Clock(at=rig.broker.now, is_open=True, next_open=close_at, next_close=close_at)

    rig.broker.clock = slow_clock
    rig.ex.execute()
    assert rig.broker.sent == []


def test_waiting_entries_are_cancelled_even_if_reconciling_crashes(rig, monkeypatch):
    pid = rig.spread()
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.behavior = "work"
    rig.later(days=1)
    entry = rig.write("P-2026-12-01-005")
    rig.ex.propose(entry)
    rig.ex.execute()
    assert rig.state_of(entry) is State.SUBMITTED
    rig.broker.acts = [event("assignment", CALL55, 1, "a9")]

    def broken(e):
        raise OSError("disk full")

    monkeypatch.setattr(rig.ledger, "add_event", broken)
    with pytest.raises(OSError):
        rig.ex.reconcile()
    assert rig.broker.cancelled


def test_an_event_only_affects_trades_opened_before_it(rig):
    from trader.models import Fill

    def fill(pid, side, day, symbol=CALL55):
        return Fill(proposal_id=pid, broker_order_id="B", symbol=symbol, side=side, qty=1,
                    price=D(1), pessimistic_price=D(1), at=datetime(2026, 11, day, 15, tzinfo=UTC))  # fmt: skip

    later = rig.spread("P-2026-11-30-002")
    rig.ledger.move(
        later, State.VALIDATED, by="t", at=START, proposal_hash=rig.ledger.load_proposal(later)[1]
    )
    rig.ledger.add_event(Event(id="old", at=datetime(2026, 11, 26, 5, tzinfo=UTC), kind="assignment",
                               symbol=CALL55, qty=1))  # fmt: skip
    rig.ledger.add_fill(fill(later, "buy", 30, CALL50))
    rig.ledger.add_fill(fill(later, "sell", 30))
    (t,) = rig.ledger.open_trades()
    assert len(t.legs) == 2  # the earlier assignment can't eat this trade's sold call


def test_a_part_filled_order_whose_filled_part_closed_still_takes_a_slot(rig):
    rig.broker.behavior = "work"
    legs = [{"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 2}]
    pid = rig.write(legs=legs, plain_summary={"max_loss_usd": 400, "max_gain_usd": None, "breakeven": 52, "needs": "n"})  # fmt: skip
    rig.ex.propose(pid)
    rig.ex.execute()
    rig.broker.fill(pid, 1)
    rig.ex.reconcile()
    from trader.models import Fill

    cid = rig.close(of=pid)
    rig.ledger.move(
        cid, State.VALIDATED, by="t", at=START, proposal_hash=rig.ledger.load_proposal(cid)[1]
    )
    rig.ledger.add_fill(Fill(proposal_id=cid, broker_order_id="C", at=START, symbol=CALL50, side="sell",
                             qty=1, price=D(2), pessimistic_price=D(2)))  # fmt: skip
    assert rig.ledger.open_trades() == []
    (waiting,) = rig.ledger.working_trades()
    assert waiting.counts_as_position is True


def test_loss_baselines_come_from_the_brokers_daily_closes(rig):
    rig.broker.now = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)  # Tuesday
    rig.broker.closes = {date(2026, 11, 27): D(10000), date(2026, 11, 30): D(12000)}
    rig.broker.equity = D(10500)
    c = rig.ex.context(rig.ledger.load_proposal(rig.write("P-2026-12-01-001"))[0])
    assert c.week_start_equity == 10000  # Friday's close: up $500 this week
    assert c.day_start_equity == 12000  # Monday's close: down $1,500 today


def test_the_first_high_water_mark_uses_the_brokers_history(rig):
    rig.broker.closes = {date(2026, 11, 20): D(10000), date(2026, 11, 27): D(9500)}
    rig.broker.equity = D(8900)
    rig.ex.reconcile()
    assert rig.ledger.high_water_mark() == 10000
    assert "below its high" in rig.halts.active()


def test_short_stock_has_no_loss_limit(rig):
    rig.broker.held = {"AAPL": -100}
    c = rig.ex.context(rig.ledger.load_proposal(rig.write())[0])
    assert c.stock_value["AAPL"] == D("Infinity")


def test_activity_is_read_for_a_bounded_window(rig):
    """Run daily for months: each look reaches back about two months, not to the first fill."""
    opened(rig)
    rig.later(days=100)
    rig.ex.reconcile()
    rig.later(days=1)
    rig.ex.reconcile()
    today = date(2026, 11, 30) + timedelta(days=101)
    assert rig.broker.looked_since[-1] == today - timedelta(days=60) - timedelta(days=7)


# --- found by Codex's third look, 2026-11-25 --------------------------------------------


def test_an_assignment_only_uses_contracts_filled_before_it(rig):
    """A sells one, B sells one, both are assigned, then A sells another. A still holds one."""
    from trader.models import Fill

    def short(pid, day):
        return Fill(proposal_id=pid, broker_order_id="B", symbol=CALL55, side="sell", qty=1,
                    price=D(1), pessimistic_price=D(1), at=datetime(2026, 11, day, 15, tzinfo=UTC))  # fmt: skip

    def long(pid, day):
        return short(pid, day).model_copy(update={"symbol": CALL50, "side": "buy"})

    a = rig.spread("P-2026-11-30-001", legs=[
        {"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-31", "qty": 2},
        {"side": "sell", "type": "call", "strike": 55, "expiry": "2026-12-31", "qty": 2},
    ], plain_summary={"max_loss_usd": 210, "max_gain_usd": 790, "breakeven": 51.05, "needs": "n"})  # fmt: skip
    b = rig.spread("P-2026-11-30-002")
    for pid in (a, b):
        rig.ledger.move(
            pid, State.VALIDATED, by="t", at=START, proposal_hash=rig.ledger.load_proposal(pid)[1]
        )
    rig.ledger.add_fill(long(a, 2))
    rig.ledger.add_fill(short(a, 2))
    rig.ledger.add_fill(long(b, 3))
    rig.ledger.add_fill(short(b, 3))
    rig.ledger.add_event(Event(id="x", at=datetime(2026, 11, 4, 5, tzinfo=UTC), kind="assignment",
                               symbol=CALL55, qty=2))  # fmt: skip
    rig.ledger.add_fill(long(a, 5))
    rig.ledger.add_fill(short(a, 5))
    trades = {t.id: t for t in rig.ledger.open_trades()}
    short_a = [x for x in trades[a].legs if x.side == "sell"]
    assert short_a and short_a[0].qty == 1
    assert [x.side for x in trades[b].legs] == ["buy"]


def test_activity_is_read_from_a_week_before_the_last_reconcile(rig):
    opened(rig)
    rig.ex.reconcile()
    rig.later(days=90)  # the program didn't run for three months
    rig.ex.reconcile()
    assert rig.broker.looked_since[-1] == date(2026, 11, 30) - timedelta(days=7)


def test_a_new_accounts_first_week_counts_its_opening_value(rig):
    rig.ledger.add_snapshot(datetime(2026, 11, 30, 15, tzinfo=UTC), D(10000), D(10000))  # Monday
    rig.broker.now = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)  # Tuesday
    rig.broker.closes = {date(2026, 11, 30): D(9000)}  # the account's only close
    rig.broker.equity = D(9000)
    c = rig.ex.context(rig.ledger.load_proposal(rig.write("P-2026-12-01-001"))[0])
    assert c.week_start_equity == 10000


def test_an_order_that_slips_out_as_a_halt_lands_is_cancelled(rig):
    rig.broker.behavior = "work"
    pid = rig.write()
    rig.ex.propose(pid)
    submit = rig.broker.submit

    def racing(ticket):
        order = submit(ticket)
        rig.halts.set("manual", "stop", by="owner", at=START)  # lands just after sending
        return order

    rig.broker.submit = racing
    rig.ex.execute()
    assert rig.broker.cancelled == ["B1"]
    assert rig.state_of(pid) is State.CANCELLED


# --- closes during a drawdown halt, owner's decision 2026-11-25 -------------------------


def drawdown_halt(rig):
    rig.halts.set("drawdown", "the account is 11% below its high", by="reconcile", at=START)


def test_a_close_goes_out_during_a_drawdown_halt_and_entries_wait(rig):
    opened(rig)
    rig.later(days=1)
    entry = rig.write("P-2026-12-01-009")
    rig.ex.propose(entry)  # checked before the halt
    drawdown_halt(rig)
    cid = rig.close()
    assert rig.ex.propose(cid).allowed
    result = rig.ex.execute()
    assert rig.state_of(cid) is State.FILLED
    assert rig.state_of(entry) is State.VALIDATED  # untouched, not sent
    assert result.held_back == [entry]
    assert len(rig.broker.sent) == 2  # the first trade, then its close
    assert result.halted


@pytest.mark.parametrize("kind", ["manual", "mismatch", "assignment", "unknown_orders"])
def test_other_halts_still_block_closes(rig, kind):
    opened(rig)
    rig.later(days=1)
    cid = rig.close()
    rig.ex.propose(cid)
    rig.halts.set(kind, "stop", by="t", at=START)
    rig.ex.execute()
    assert rig.state_of(cid) is State.VALIDATED
    assert len(rig.broker.sent) == 1


def test_a_close_on_the_day_a_trade_opened(rig):
    opened(rig)
    rig.later(minutes=30)
    cid = rig.close("P-2026-11-30-002")
    assert rig.ex.propose(cid).allowed
    rig.ex.execute()
    assert rig.state_of(cid) is State.FILLED


# --- dividends --------------------------------------------------------------------------


def test_a_sold_call_is_checked_against_real_dividend_dates(rig):
    rig.broker.ex_dates = [date(2026, 12, 8)]
    assert set(rig.ex.propose(rig.spread()).failures) == {"dividend_clear"}


def test_dividend_dates_that_cant_be_read_stop_a_sold_call(rig):
    def broken(symbol, first, last):
        raise BrokerError("no answer")

    rig.broker.ex_dividends = broken
    assert set(rig.ex.propose(rig.spread()).failures) == {"dividend_clear"}


def test_a_trade_that_sells_no_call_never_asks_about_dividends(rig):
    rig.broker.ex_dividends = lambda *a: pytest.fail("asked about dividends")
    assert rig.ex.propose(rig.write()).allowed
