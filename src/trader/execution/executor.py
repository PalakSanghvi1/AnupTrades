"""Turn checked proposals into paper orders. Plain code, no judgment.

The order of steps matters. An order is written down as submitted before it is sent, and it
carries the proposal's id, so a crash or a lost answer can never send the same trade twice.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from trader.brokers.base import BrokerError, OrderRejected, TradingBroker
from trader.config import Config
from trader.data.company import CompanyData, CompanyDataError
from trader.execution.halts import Halts
from trader.ledger.store import WORKING, Ledger, LedgerError, new_york_date, occ_symbol
from trader.models import (
    AccountSnapshot,
    Action,
    BrokerOrder,
    Event,
    Fill,
    OrderTicket,
    Proposal,
    State,
    TicketLeg,
)
from trader.risk import rules
from trader.risk.context import Context
from trader.risk.engine import Verdict, evaluate

ID = re.compile(r"P-\d{4}-\d{2}-\d{2}-\d{3}")
# How long to wait before deciding an order the broker doesn't know about never arrived.
GIVE_UP = timedelta(minutes=5)
POLL_SECONDS = 2
# No order is sent this close to the bell; one could be queued for the next day.
CUTOFF_BEFORE_CLOSE = timedelta(minutes=5)
# Assignment and exercise can be reported days after the fill they relate to.
ACTIVITY_LOOKBACK = timedelta(days=7)
# Older activity belongs to positions long closed, since no option is held past 45 days.
ACTIVITY_WINDOW = timedelta(days=60)
# How far back to look for the account's highest daily close, the first time.
HISTORY_FOR_HIGH = timedelta(days=365)
BY_SETTINGS = "settings: approval not required"


class ProposalError(Exception):
    """This proposal can't be used that way."""


class UnknownFill(Exception):
    """The broker says an order filled, but not at what price or how much."""


@dataclass(frozen=True)
class Reconciled:
    problems: list[str]
    new_events: list[Event]
    snapshot: AccountSnapshot


@dataclass
class Outcome:
    proposal_id: str
    state: State
    reason: str = ""


@dataclass
class Execution:
    halted: str | None = None
    outcomes: list[Outcome] = field(default_factory=list)
    held_back: list[str] = field(default_factory=list)  # entries waiting out a halt


class Executor:
    def __init__(
        self,
        config: Config,
        broker: TradingBroker,
        companies: CompanyData,
        ledger: Ledger,
        halts: Halts,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None],
        polls: int = 10,
    ) -> None:
        self._config, self._broker, self._companies = config, broker, companies
        self._ledger, self._halts = ledger, halts
        self._now, self._sleep, self._polls = now, sleep, polls

    # --- checking -----------------------------------------------------------------------

    def context(self, p: Proposal) -> Context:
        """Everything the rules need, fetched now."""
        now = self._now()
        today = new_york_date(now)
        opening = p.action is Action.OPEN
        expiries = [leg.expiry for leg in p.legs]
        stocks = [x for x in self._broker.positions() if x.asset == "stock"]
        stock_value: dict[str, Decimal] = {}
        if stocks:
            prices = self._broker.last_trades(sorted({x.symbol for x in stocks}))
            for x in stocks:
                # Short stock can rise without limit; long stock can fall to zero.
                value = (
                    Decimal("Infinity")
                    if x.qty < 0
                    else abs(x.qty) * max(x.avg_price, prices[x.symbol].price)
                )
                stock_value[x.underlying] = stock_value.get(x.underlying, Decimal(0)) + value
        earnings = None
        if opening:
            try:
                earnings = self._companies.facts(p.underlying)
            except CompanyDataError:
                earnings = None  # the earnings rule treats this as not known
        return Context(
            config=self._config,
            now=now,
            clock=self._broker.clock(),
            account=self._broker.account(),
            halt=self._halts.active(),
            halt_kinds=self._halts.kinds(),
            contracts=self._broker.chain(p.underlying, min(expiries), max(expiries)),
            average_volume=self._broker.average_volume(p.underlying) if opening else None,
            earnings=earnings,
            trading_days=self._broker.trading_days(today, today + timedelta(days=60)),
            open_trades=self._ledger.open_trades(),
            working_trades=self._ledger.working_trades(),
            stock_value=stock_value,
            entries_today=self._ledger.entries_on(today),
            closing=self._ledger.pending_closes(exclude=p.id),
            **self._starts(today),
            high_water_mark=self._ledger.high_water_mark(),
        )

    def _starts(self, today: date) -> dict[str, Decimal | None]:
        """Equity at the last close before today and before this week, from the broker.

        Our own snapshots are used only if the broker has no closes, as with a new account.
        """
        monday = today - timedelta(days=today.weekday())
        closes = self._broker.equity_closes(today - timedelta(days=21), today - timedelta(days=1))
        if not closes:
            return {
                "day_start_equity": self._ledger.day_start_equity(today),
                "week_start_equity": self._ledger.week_start_equity(today),
            }
        days = sorted(closes)
        before_week = [d for d in days if d < monday]
        if before_week:
            week = closes[before_week[-1]]
        else:
            # A new account: its first close, or what we recorded before it, whichever is
            # higher, so a loss on its first day still counts.
            recorded = self._ledger.week_start_equity(today)
            week = max(closes[days[0]], recorded) if recorded is not None else closes[days[0]]
        return {"day_start_equity": closes[days[-1]], "week_start_equity": week}

    def _load(self, proposal_id: str) -> tuple[Proposal, str]:
        if not ID.fullmatch(proposal_id):
            raise ProposalError(f"{proposal_id!r} isn't a proposal id")
        return self._ledger.load_proposal(proposal_id)

    def propose(self, proposal_id: str) -> Verdict:
        """Check a proposal against every rule and record the verdict. Sends nothing."""
        p, fingerprint = self._load(proposal_id)
        if proposal_id in self._ledger.states():
            raise ProposalError(f"{proposal_id} was already proposed; use a new id")
        self.reconcile()
        verdict = evaluate(p, self.context(p))
        at = self._now()
        if not verdict.allowed:
            self._ledger.move(
                proposal_id, State.REJECTED, by="risk engine", at=at,
                reason=verdict.reason or "no rules ran", proposal_hash=fingerprint,
            )  # fmt: skip
            return verdict
        self._ledger.move(
            proposal_id, State.VALIDATED, by="risk engine", at=at, proposal_hash=fingerprint
        )
        if self._config.settings.approval.required:
            self._ledger.move(proposal_id, State.AWAITING_APPROVAL, by="settings", at=at)
        return verdict

    # --- approvals ----------------------------------------------------------------------

    def approve(self, proposal_id: str, *, by: str) -> None:
        p = self._waiting(proposal_id)
        at = self._now()
        ttl = timedelta(minutes=self._config.settings.approval.proposal_ttl_minutes)
        if at - p.created_at > ttl:
            self._ledger.move(
                proposal_id, State.EXPIRED, by="executor", at=at, reason="approved too late"
            )
            raise ProposalError(f"{proposal_id} has expired")
        self._decide(proposal_id, "approved", by, at)
        self._ledger.move(proposal_id, State.APPROVED, by=by, at=at)

    def decline(self, proposal_id: str, *, by: str) -> None:
        self._waiting(proposal_id)
        at = self._now()
        self._decide(proposal_id, "declined", by, at)
        self._ledger.move(proposal_id, State.DECLINED, by=by, at=at)

    def _waiting(self, proposal_id: str) -> Proposal:
        p, _ = self._load(proposal_id)
        if self._config.settings.approval.mode != "session":
            raise ProposalError("approvals are given by merging the pull request")
        if self._ledger.states().get(proposal_id) is not State.AWAITING_APPROVAL:
            raise ProposalError(f"{proposal_id} isn't waiting for approval")
        return p

    def _decide(self, proposal_id: str, decision: str, by: str, at: datetime) -> None:
        path = self._ledger.proposal_path(proposal_id).parents[1] / "approvals"
        path.mkdir(parents=True, exist_ok=True)
        record = {"proposal_id": proposal_id, "decision": decision, "by": by, "at": at.isoformat()}
        (path / f"{proposal_id}.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )

    # --- sending ------------------------------------------------------------------------

    def execute(self) -> Execution:
        """Send every proposal that is ready. Each is checked again first."""
        self.reconcile()
        halt = self._halts.active()
        if halt and not self._halts.allows_closes():
            return Execution(halted=halt)
        result = Execution()
        for proposal_id, state in self._ledger.states().items():
            if state not in (State.VALIDATED, State.APPROVED):
                continue
            if self._halts.active():
                # A halt can land just after an order goes out. Don't let an entry fill.
                self._cancel_waiting_entries()
                if not self._halts.allows_closes():
                    break
                if not self._is_close(proposal_id):
                    result.held_back.append(proposal_id)  # untouched until the owner resumes
                    continue
            outcome = self._execute_one(proposal_id, state)
            if outcome:
                result.outcomes.append(outcome)
        if self._halts.active():
            self._cancel_waiting_entries()
        self._wait_for_fills()
        states = self._ledger.states()
        for outcome in result.outcomes:
            outcome.state = states[outcome.proposal_id]
        result.halted = self._halts.active()
        return result

    def _execute_one(self, proposal_id: str, state: State) -> Outcome | None:
        required = self._config.settings.approval.required
        if state is State.VALIDATED:
            if required:
                return None  # it was checked while approval was off; it has to be proposed again
            self._ledger.move(proposal_id, State.APPROVED, by=BY_SETTINGS, at=self._now())
        elif required and self._ledger.history(proposal_id)[-1].by == BY_SETTINGS:
            return self._expire(proposal_id, "approval is now required, and nobody approved this")
        try:
            p, fingerprint = self._load(proposal_id)
        except LedgerError as e:
            return self._expire(proposal_id, str(e))
        checked = [r.proposal_hash for r in self._ledger.history(proposal_id) if r.proposal_hash]
        if checked[-1:] != [fingerprint]:
            return self._expire(proposal_id, "the proposal changed after it was checked")
        context = self.context(p)
        verdict = evaluate(p, context)
        if not verdict.allowed:
            return self._expire(proposal_id, verdict.reason or "no rules ran")
        # Gathering the data takes time. Check again what could have changed meanwhile, and
        # check for a halt last of all, right before sending.
        stale = self._gone_stale(p, context)
        if stale:
            return self._expire(proposal_id, stale)
        if self._halts.active() and not (p.action is Action.CLOSE and self._halts.allows_closes()):
            return None
        self._send(p, context)
        return Outcome(proposal_id, State.SUBMITTED)

    def _is_close(self, proposal_id: str) -> bool:
        try:
            return self._load(proposal_id)[0].action is Action.CLOSE
        except (LedgerError, ProposalError):
            return False

    def _gone_stale(self, p: Proposal, context: Context) -> str | None:
        clock = self._broker.clock()
        now = self._now()  # after the clock answers, so slow answers count
        limit = self._config.risk.orders.max_quote_age_seconds
        for leg in p.legs:
            option = context.find(leg)
            if option is None or option.quote is None or not option.quote.is_fresh(now, limit):
                return "a quote went stale before the order could be sent"
        if not clock.is_open:
            return "the market closed before the order could be sent"
        if now > clock.next_close - CUTOFF_BEFORE_CLOSE:
            return "too close to the close to send an order"
        return None

    def _expire(self, proposal_id: str, reason: str) -> Outcome:
        self._ledger.move(proposal_id, State.EXPIRED, by="executor", at=self._now(), reason=reason)
        return Outcome(proposal_id, State.EXPIRED, reason)

    def _send(self, p: Proposal, context: Context) -> None:
        ticket = self._ticket(p, context)
        # Recorded before it's sent, so it can never be sent again.
        self._ledger.move(
            p.id, State.SUBMITTED, by="executor", at=self._now(),
            pessimistic=self._pessimistic(p, context),
        )  # fmt: skip
        try:
            order = self._broker.submit(ticket)
        except BrokerError as problem:
            # It may or may not have arrived. Never send it again; look for it instead.
            try:
                found = self._broker.find_order(p.id)
            except BrokerError:
                found = None
            if found is None and isinstance(problem, OrderRejected):
                self._ledger.move(
                    p.id, State.REJECTED, by="broker", at=self._now(), reason=str(problem)
                )
                return
            if found is None:
                self._halts.set(
                    "order_unknown", f"whether {p.id} reached the broker isn't known ({problem})",
                    by="executor", at=self._now(),
                )  # fmt: skip
                return
            order = found
        self._record(p.id, order)

    @staticmethod
    def _ticket(p: Proposal, context: Context) -> OrderTicket:
        receives = rules.receives_money(p, context)
        if receives is None:
            raise LedgerError(f"can't tell whether {p.id} pays or receives money")
        return OrderTicket(
            client_order_id=p.id,
            qty=p.legs[0].qty,
            # Positive means we pay, negative means we receive (Alpaca's convention).
            limit_price=-p.limit_price if receives else p.limit_price,
            legs=[
                TicketLeg(
                    symbol=occ_symbol(p.underlying, leg),
                    side=leg.side,
                    opening=p.action is Action.OPEN,
                )
                for leg in p.legs
            ],
        )

    @staticmethod
    def _pessimistic(p: Proposal, context: Context) -> Mapping[str, Decimal]:
        prices = {}
        for leg in p.legs:
            option = context.find(leg)
            if option is None or option.quote is None:
                raise LedgerError(f"no quote to record for {p.id}")
            if option.symbol != occ_symbol(p.underlying, leg):
                raise LedgerError(f"the quote for {p.id} is for a different option")
            quote = option.quote
            prices[occ_symbol(p.underlying, leg)] = quote.ask if leg.side == "buy" else quote.bid
        return prices

    def _wait_for_fills(self) -> None:
        for _ in range(self._polls):
            if not any(s in WORKING for s in self._ledger.states().values()):
                return
            self._sleep(POLL_SECONDS)
            self.sync()

    # --- keeping up with the broker -----------------------------------------------------

    def sync(self) -> None:
        """Bring every order that isn't finished up to date."""
        for proposal_id, state in self._ledger.states().items():
            if state not in WORKING:
                continue
            order = self._broker.find_order(proposal_id)
            if order is not None:
                self._record(proposal_id, order)
            elif self._now() - self._ledger.history(proposal_id)[-1].at > GIVE_UP:
                self._ledger.move(
                    proposal_id, State.CANCELLED, by="executor", at=self._now(),
                    reason="the broker has no such order",
                )  # fmt: skip

    def _record(self, proposal_id: str, order: BrokerOrder) -> None:
        try:
            self._record_fills(proposal_id, order)
        except UnknownFill as e:
            self._halts.set("unknown_fill", str(e), by="executor", at=self._now())
            return
        state = self._ledger.states()[proposal_id]
        target = {
            "filled": State.FILLED,
            "partial": State.PARTIALLY_FILLED,
            "cancelled": State.CANCELLED,
            "rejected": State.REJECTED if state is State.SUBMITTED else State.CANCELLED,
        }.get(order.status)
        if target is None or target is state:
            return
        self._ledger.move(
            proposal_id, target, by="broker", at=self._now(),
            reason="the broker rejected the order" if target is State.REJECTED else "",
            broker_order_id=order.broker_order_id,
        )  # fmt: skip

    def _record_fills(self, proposal_id: str, order: BrokerOrder) -> None:
        """Add only what is new since last time."""
        p = self._ledger.checked_proposal(proposal_id)
        expected = {occ_symbol(p.underlying, x) for x in p.legs}
        reported = {x.symbol for x in order.legs}
        quantities = {x.qty for x in order.legs}
        if order.legs and (reported != expected or len(quantities) != 1):
            raise UnknownFill(f"the broker's legs for {proposal_id} don't match the proposal")
        if order.status == "filled" and quantities != {p.legs[0].qty}:
            raise UnknownFill(f"{proposal_id} is filled, but not every leg shows it")
        mine = [f for f in self._ledger.fills() if f.proposal_id == proposal_id]
        worst: Mapping[str, Decimal] = {}
        for row in self._ledger.history(proposal_id):
            worst = row.pessimistic or worst
        if order.status == "filled" and not any(x.qty for x in order.legs):
            raise UnknownFill(f"{proposal_id} is filled, but the broker gave no quantity")
        new = []
        for leg in order.legs:
            had = [f for f in mine if f.symbol == leg.symbol]
            qty = leg.qty - sum(f.qty for f in had)
            if qty == 0:
                continue
            if qty < 0 or leg.avg_price is None or leg.symbol not in worst:
                raise UnknownFill(f"the quantity or price filled for {proposal_id} isn't known")
            cost = leg.avg_price * leg.qty - sum((f.price * f.qty for f in had), Decimal(0))
            new.append(
                Fill(
                    proposal_id=proposal_id,
                    broker_order_id=order.broker_order_id,
                    at=self._now(),
                    symbol=leg.symbol,
                    side=leg.side,
                    qty=qty,
                    price=(cost / qty).quantize(Decimal("0.0001")),
                    pessimistic_price=worst[leg.symbol],
                )
            )
        for fill in new:
            self._ledger.add_fill(fill)

    def reconcile(self) -> Reconciled:
        """Compare our record with the broker's. Any difference halts trading."""
        try:
            return self._reconcile()
        except BaseException:
            # If a halt was set before things went wrong, waiting entries still must not fill.
            if self._halts.active():
                try:
                    self._cancel_waiting_entries()
                except Exception:  # noqa: S110  # the original error matters more
                    pass
            raise

    def _reconcile(self) -> Reconciled:
        self.sync()
        events = self._collect_events()
        expected = self._ledger.expected_positions()
        actual: dict[str, int] = {}
        for x in self._broker.positions():
            actual[x.symbol] = actual.get(x.symbol, 0) + x.qty
        problems = [
            f"{s}: we expect {expected.get(s, 0)}, the broker has {actual.get(s, 0)}"
            for s in sorted(expected.keys() | actual.keys())
            if expected.get(s, 0) != actual.get(s, 0)
        ]
        at = self._now()
        if problems:
            self._halts.set(
                "mismatch", "our records don't match the broker: " + "; ".join(problems),
                by="reconcile", at=at,
            )  # fmt: skip
        ours = {pid for pid, state in self._ledger.states().items() if state in WORKING}
        strays = [
            o.client_order_id for o in self._broker.open_orders() if o.client_order_id not in ours
        ]
        if strays:
            self._halts.set(
                "unknown_orders",
                f"the broker has open orders we don't know about: {', '.join(strays)}",
                by="reconcile", at=at,
            )  # fmt: skip
        account = self._broker.account()
        first_high = None
        if self._ledger.high_water_mark() is None:
            today = new_york_date(at)
            history = self._broker.equity_closes(today - HISTORY_FOR_HIGH, today)
            first_high = max(history.values(), default=None)
        snapshot = self._ledger.add_snapshot(
            at, account.equity, account.cash, previous_close=account.previous_close,
            first_high=first_high,
        )  # fmt: skip
        self._check_drawdown(snapshot)
        if self._halts.active():
            self._cancel_waiting_entries()
        return Reconciled(problems, events, snapshot)

    def _cancel_waiting_entries(self) -> None:
        """While halted, an order to open a trade must not fill. Closes are left to finish."""
        for proposal_id, state in self._ledger.states().items():
            if state not in WORKING:
                continue
            if self._ledger.checked_proposal(proposal_id).action is not Action.OPEN:
                continue
            order = self._broker.find_order(proposal_id)
            if order is not None and order.status in ("working", "partial"):
                self._broker.cancel(order.broker_order_id)
        self.sync()

    def _check_drawdown(self, s: AccountSnapshot) -> None:
        limit = rules.limit_usd(self._config.risk.account, "max_drawdown_halt", s.high_water_mark)
        if s.high_water_mark - s.equity >= limit:
            self._halts.set(
                "drawdown",
                f"the account is {s.drawdown_pct:.1f}% below its high of "
                f"{rules.usd(s.high_water_mark)}",
                by="reconcile", at=s.at,
            )  # fmt: skip

    def _collect_events(self) -> list[Event]:
        fills = self._ledger.fills()
        if not fills:
            return []
        known = {e.id for e in self._ledger.events()}
        # From a week before the last time we looked, so a long gap offline loses nothing.
        # Never before the first fill, and never more than a window back from that look.
        snapshots = self._ledger.snapshots()
        last_look = new_york_date(snapshots[-1].at) if snapshots else new_york_date(self._now())
        since = max(
            min(new_york_date(f.at) for f in fills) - ACTIVITY_LOOKBACK,
            min(last_look, new_york_date(self._now()) - ACTIVITY_WINDOW) - ACTIVITY_LOOKBACK,
        )
        new = [e for e in self._broker.activities(since) if e.id not in known]
        at = self._now()
        # The halt is written before the events, so a crash in between still leaves it.
        odd = [e for e in new if e.kind == "unknown"]
        if odd:
            what = ", ".join(f"{e.symbol} {e.qty:+}" for e in odd)
            self._halts.set(
                "unknown_event", f"the broker reported option activity we don't recognize: {what}",
                by="reconcile", at=at,
            )  # fmt: skip
        assigned = [e for e in new if e.kind in ("assignment", "exercise", "stock_trade")]
        if assigned:
            what = ", ".join(f"{e.kind} {e.symbol} {e.qty:+}" for e in assigned)
            self._halts.set(
                "assignment", f"options were assigned or exercised: {what}", by="reconcile", at=at
            )
        for e in new:
            self._ledger.add_event(e)
        return new

    # --- stopping -----------------------------------------------------------------------

    def halt(self, reason: str, *, by: str) -> None:
        """Stop everything, then cancel any order still waiting."""
        self._halts.set("manual", reason, by=by, at=self._now())
        for proposal_id, state in self._ledger.states().items():
            if state in WORKING:
                order = self._broker.find_order(proposal_id)
                if order is not None and order.status in ("working", "partial"):
                    self._broker.cancel(order.broker_order_id)
        self.sync()
