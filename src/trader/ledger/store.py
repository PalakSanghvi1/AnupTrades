"""Our own record of what happened. Lines are only ever added, never changed.

The broker is the source of truth. This record is compared against it on every run.
"""

import hashlib
import os
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ValidationError

from trader.models import (
    AccountSnapshot,
    Action,
    Event,
    Fill,
    Leg,
    Order,
    Proposal,
    State,
)
from trader.risk.context import NEW_YORK, OpenTrade
from trader.risk.structure import Unclassifiable, analyze

WORKING = frozenset({State.SUBMITTED, State.PARTIALLY_FILLED})


class LedgerError(Exception):
    """The record is damaged or doesn't add up. Take no trading action."""


def occ_symbol(underlying: str, leg: Leg) -> str:
    """The standard name of an option, such as AAPL261231C00050000."""
    strike = leg.strike * 1000
    if strike != int(strike):
        raise LedgerError(f"strike {leg.strike} can't be written as an option symbol")
    kind = "C" if leg.type == "call" else "P"
    return f"{underlying.replace('.', '')}{leg.expiry:%y%m%d}{kind}{int(strike):08d}"


def new_york_date(at: datetime) -> date:
    return at.astimezone(NEW_YORK).date()


class Ledger:
    def __init__(self, state: Path) -> None:
        self._state = state

    # --- files --------------------------------------------------------------------------

    def _read[M: BaseModel](self, name: str, model: type[M]) -> list[M]:
        path = self._state / name
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as e:
            raise LedgerError(f"{name} can't be read ({type(e).__name__})") from None
        out = []
        for n, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                out.append(model.model_validate_json(line))
            except ValidationError:
                raise LedgerError(f"{name} line {n} is damaged") from None
        return out

    def _append(self, name: str, row: BaseModel) -> None:
        self._state.mkdir(parents=True, exist_ok=True)
        with (self._state / name).open("a", encoding="utf-8", newline="\n") as f:
            f.write(row.model_dump_json() + "\n")
            f.flush()
            os.fsync(f.fileno())

    def orders(self) -> list[Order]:
        rows = self._read("orders.jsonl", Order)
        last: dict[str, State] = {}
        for n, row in enumerate(rows, 1):
            if row.from_state != last.get(row.proposal_id, State.PROPOSED):
                raise LedgerError(f"orders.jsonl line {n} doesn't follow from the one before")
            last[row.proposal_id] = row.to_state
        return rows

    def fills(self) -> list[Fill]:
        return self._read("fills.jsonl", Fill)

    def snapshots(self) -> list[AccountSnapshot]:
        return self._read("equity.jsonl", AccountSnapshot)

    def events(self) -> list[Event]:
        return self._read("events.jsonl", Event)

    def add_fill(self, fill: Fill) -> None:
        self._append("fills.jsonl", fill)

    def add_event(self, event: Event) -> None:
        self._append("events.jsonl", event)

    # --- proposals ----------------------------------------------------------------------

    def proposal_path(self, proposal_id: str) -> Path:
        return self._state / "proposals" / f"{proposal_id}.json"

    def load_proposal(self, proposal_id: str) -> tuple[Proposal, str]:
        """The proposal and a fingerprint of the exact file it came from."""
        path = self.proposal_path(proposal_id)
        try:
            data = path.read_bytes()
            p = Proposal.model_validate_json(data)
        except OSError:
            raise LedgerError(f"{path.name} can't be read") from None
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(x) for x in err['loc']) or 'proposal'}: {err['msg']}"
                for err in e.errors(include_url=False, include_input=False)
            )
            raise LedgerError(f"{path.name} isn't a valid proposal: {problems}") from None
        if p.id != proposal_id:
            raise LedgerError(f"{path.name} contains a proposal with a different id")
        return p, hashlib.sha256(data).hexdigest()

    # --- states -------------------------------------------------------------------------

    def states(self) -> dict[str, State]:
        return {row.proposal_id: row.to_state for row in self.orders()}

    def history(self, proposal_id: str) -> list[Order]:
        return [row for row in self.orders() if row.proposal_id == proposal_id]

    def move(
        self,
        proposal_id: str,
        to: State,
        *,
        by: str,
        at: datetime,
        reason: str = "",
        broker_order_id: str | None = None,
        proposal_hash: str | None = None,
        pessimistic: Mapping[str, Decimal] | None = None,
    ) -> None:
        """Record that a proposal reached a new state. Impossible steps are refused."""
        current = self.states().get(proposal_id, State.PROPOSED)
        try:
            row = Order(
                proposal_id=proposal_id,
                at=at,
                from_state=current,
                to_state=to,
                by=by,
                reason=reason,
                broker_order_id=broker_order_id,
                proposal_hash=proposal_hash,
                pessimistic=dict(pessimistic) if pessimistic is not None else None,
            )
        except ValidationError:
            raise LedgerError(f"{proposal_id} can't go from {current} to {to}") from None
        self._append("orders.jsonl", row)

    # --- what we should be holding ------------------------------------------------------

    def expected_positions(self) -> dict[str, int]:
        held: dict[str, int] = {}
        for f in self.fills():
            held[f.symbol] = held.get(f.symbol, 0) + (f.qty if f.side == "buy" else -f.qty)
        for e in self.events():
            before = held.get(e.symbol, 0)
            if e.kind == "stock_trade":
                held[e.symbol] = before + e.qty
            else:
                # Assignment, exercise and expiration always move a position toward zero.
                gone = min(abs(e.qty), abs(before))
                held[e.symbol] = before - gone if before > 0 else before + gone
        return {s: q for s, q in held.items() if q}

    def open_trades(self) -> list[OpenTrade]:
        """Trades still held, with what each can still lose."""
        fills, events = self.fills(), self.events()
        by_proposal: dict[str, list[Fill]] = {}
        for f in fills:
            by_proposal.setdefault(f.proposal_id, []).append(f)
        proposals = {pid: self.load_proposal(pid)[0] for pid in by_proposal}
        # How much of each option has gone through assignment, exercise or expiration.
        gone = {}
        for e in events:
            if e.kind != "stock_trade":
                gone[e.symbol] = gone.get(e.symbol, 0) + abs(e.qty)
        out = []
        for pid, own in by_proposal.items():
            p = proposals[pid]
            if p.action is not Action.OPEN:
                continue
            closing = [f for q in proposals.values() if q.closes == pid for f in by_proposal[q.id]]
            out += self._remaining(p, own, closing, gone)
        return out

    @staticmethod
    def _remaining(
        p: Proposal, own: Sequence[Fill], closing: Sequence[Fill], gone: dict[str, int]
    ) -> Iterable[OpenTrade]:
        left: list[Leg] = []
        net = Decimal(0)  # per share, positive means we paid
        for leg in p.legs:
            symbol = occ_symbol(p.underlying, leg)
            mine = [f for f in own if f.symbol == symbol]
            bought = sum(f.qty for f in mine)
            if not bought:
                continue
            paid = sum((f.price * f.qty for f in mine), Decimal(0)) / bought
            net += paid if leg.side == "buy" else -paid
            closed = sum(f.qty for f in closing if f.symbol == symbol)
            used = min(gone.get(symbol, 0), bought - closed)
            gone[symbol] = gone.get(symbol, 0) - used
            remaining = bought - closed - used
            if remaining < 0:
                raise LedgerError(f"{p.id} has closed more of {symbol} than it opened")
            if remaining:
                left.append(leg.model_copy(update={"qty": remaining}))
        if not left:
            return
        max_loss, is_credit = Ledger._loss(p, left, net)
        yield OpenTrade(
            id=p.id,
            strategy=p.strategy,
            underlying=p.underlying,
            legs=left,
            opened_at=min(f.at for f in own),
            max_loss=max_loss,
            is_credit=is_credit,
        )

    @staticmethod
    def _loss(p: Proposal, left: Sequence[Leg], net: Decimal) -> tuple[Decimal, bool]:
        """What can still be lost. If the legs no longer match, assume the whole plan."""
        planned = analyze(p.strategy, p.legs, p.limit_price)
        price = -net if planned.is_credit else net
        try:
            return analyze(p.strategy, left, price).max_loss, planned.is_credit
        except Unclassifiable:
            return planned.max_loss, planned.is_credit

    def working_trades(self) -> list[OpenTrade]:
        """Orders to open a trade that may still fill, counted in full."""
        out = []
        for pid, state in self.states().items():
            if state not in WORKING:
                continue
            p, _ = self.load_proposal(pid)
            if p.action is not Action.OPEN:
                continue
            s = analyze(p.strategy, p.legs, p.limit_price)
            out.append(
                OpenTrade(
                    id=p.id,
                    strategy=p.strategy,
                    underlying=p.underlying,
                    legs=p.legs,
                    opened_at=self.history(pid)[-1].at,
                    max_loss=s.max_loss,
                    is_credit=s.is_credit,
                )
            )
        return out

    def entries_on(self, day: date) -> int:
        count = 0
        for row in self.orders():
            if row.to_state is State.SUBMITTED and new_york_date(row.at) == day:
                p, _ = self.load_proposal(row.proposal_id)
                count += p.action is Action.OPEN
        return count

    # --- equity -------------------------------------------------------------------------

    def high_water_mark(self) -> Decimal | None:
        rows = self.snapshots()
        return rows[-1].high_water_mark if rows else None

    def add_snapshot(
        self, at: datetime, equity: Decimal, cash: Decimal, *, reset_high: bool = False
    ) -> AccountSnapshot:
        before = self.high_water_mark()
        high = equity if reset_high or before is None else max(before, equity)
        row = AccountSnapshot(at=at, equity=equity, cash=cash, high_water_mark=high)
        self._append("equity.jsonl", row)
        return row

    def _start_of(self, first_day: date) -> Decimal | None:
        """The last equity recorded before a day, or the first recorded since."""
        rows = self.snapshots()
        before = [r for r in rows if new_york_date(r.at) < first_day]
        if before:
            return before[-1].equity
        return rows[0].equity if rows else None

    def day_start_equity(self, today: date) -> Decimal | None:
        return self._start_of(today)

    def week_start_equity(self, today: date) -> Decimal | None:
        return self._start_of(today - timedelta(days=today.weekday()))
