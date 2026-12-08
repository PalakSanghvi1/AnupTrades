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
    STOCK_WORKING,
    AccountSnapshot,
    Action,
    Event,
    Fill,
    Leg,
    Order,
    Proposal,
    State,
    StockOrder,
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

    def stock_orders(self) -> dict[str, StockOrder]:
        """Where each stock order stands: its newest line, oldest order first."""
        out: dict[str, StockOrder] = {}
        for n, row in enumerate(self._read("stock_orders.jsonl", StockOrder), 1):
            before = out.get(row.id)
            if before is not None and (
                (row.symbol, row.side, row.qty, row.limit_price)
                != (before.symbol, before.side, before.qty, before.limit_price)
                or row.filled_qty < before.filled_qty
                or before.status not in STOCK_WORKING
            ):
                raise LedgerError(f"stock_orders.jsonl line {n} doesn't follow from the one before")
            out[row.id] = row
        return out

    def add_stock_order(self, row: StockOrder) -> None:
        self._append("stock_orders.jsonl", row)

    def next_stock_order_id(self, day: date) -> str:
        prefix = f"S-{day:%Y-%m-%d}-"
        used = [int(i[-3:]) for i in self.stock_orders() if i.startswith(prefix)]
        number = 1 + max(used, default=0)
        if number > 999:
            raise LedgerError(f"too many stock orders on {day}")
        return f"{prefix}{number:03d}"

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

    def checked_proposal(self, proposal_id: str) -> Proposal:
        """A proposal the record relies on. It must be exactly the file that was checked."""
        p, fingerprint = self.load_proposal(proposal_id)
        checked = [r.proposal_hash for r in self.history(proposal_id) if r.proposal_hash]
        if checked[-1:] != [fingerprint]:
            raise LedgerError(f"{proposal_id}'s file has changed since it was checked")
        return p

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
        """Apply fills and events in the order they happened. Events come first on a tie."""
        steps: list[tuple[datetime, int, Fill | Event]] = [(f.at, 1, f) for f in self.fills()]
        steps += [(e.at, 0, e) for e in self.events()]
        held: dict[str, int] = {}
        for _, _, step in sorted(steps, key=lambda x: (x[0], x[1])):
            before = held.get(step.symbol, 0)
            if isinstance(step, Fill):
                held[step.symbol] = before + (step.qty if step.side == "buy" else -step.qty)
            elif step.kind == "stock_trade":
                held[step.symbol] = before + step.qty
            elif step.kind != "unknown":
                # Assignment, exercise and expiration always move a position toward zero.
                gone = min(abs(step.qty), abs(before))
                held[step.symbol] = before - gone if before > 0 else before + gone
        # Stock is only ever added or taken away, so the order doesn't matter.
        for row in self.stock_orders().values():
            change = row.filled_qty if row.side == "buy" else -row.filled_qty
            held[row.symbol] = held.get(row.symbol, 0) + change
        return {s: q for s, q in held.items() if q}

    def open_trades(self) -> list[OpenTrade]:
        """Trades still held, with what each can still lose."""
        fills, events = self.fills(), self.events()
        by_proposal: dict[str, list[Fill]] = {}
        for f in fills:
            by_proposal.setdefault(f.proposal_id, []).append(f)
        proposals = {pid: self.checked_proposal(pid) for pid in by_proposal}
        # Assignments, exercises and expirations, oldest first. Each can only use up a
        # contract opened before it, and trades opened earlier are used up first.
        gone: dict[str, list[list]] = {}
        for e in sorted(events, key=lambda x: x.at):
            if e.kind not in ("stock_trade", "unknown"):
                gone.setdefault(e.symbol, []).append([e.at, abs(e.qty)])
        out = []
        by_open = sorted(by_proposal.items(), key=lambda kv: min(f.at for f in kv[1]))
        for pid, own in by_open:
            p = proposals[pid]
            if p.action is not Action.OPEN:
                continue
            closing = [f for q in proposals.values() if q.closes == pid for f in by_proposal[q.id]]
            out += self._remaining(p, own, closing, gone)
        return out

    @staticmethod
    def _remaining(
        p: Proposal, own: Sequence[Fill], closing: Sequence[Fill], gone: dict[str, list[list]]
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
            if closed > bought:
                raise LedgerError(f"{p.id} has closed more of {symbol} than it opened")
            used = 0
            for entry in gone.get(symbol, []):
                # Only contracts this trade already held when the event happened.
                held_then = sum(f.qty for f in mine if f.at < entry[0]) - used
                room = min(held_then, bought - closed - used)
                if room > 0 and entry[1] > 0:
                    take = min(entry[1], room)
                    entry[1] -= take
                    used += take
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
            if Ledger._uncovered(left):
                return Decimal("Infinity"), planned.is_credit
            return planned.max_loss, planned.is_credit

    @staticmethod
    def _uncovered(legs: Sequence[Leg]) -> bool:
        """Whether more options are sold than bought of any kind and expiry."""
        net: dict[tuple[str, date], int] = {}
        for x in legs:
            key = (x.type, x.expiry)
            net[key] = net.get(key, 0) + (x.qty if x.side == "buy" else -x.qty)
        return any(v < 0 for v in net.values())

    def working_trades(self) -> list[OpenTrade]:
        """Orders to open a trade that may still fill. A part-filled one counts only its rest."""
        out = []
        fills = self.fills()
        held = {t.id for t in self.open_trades()}
        for pid, state in self.states().items():
            if state not in WORKING:
                continue
            p = self.checked_proposal(pid)
            if p.action is not Action.OPEN:
                continue
            s = analyze(p.strategy, p.legs, p.limit_price)
            first = occ_symbol(p.underlying, p.legs[0])
            filled = sum(f.qty for f in fills if f.proposal_id == pid and f.symbol == first)
            total = p.legs[0].qty
            if filled >= total:
                continue
            out.append(
                OpenTrade(
                    id=p.id,
                    strategy=p.strategy,
                    underlying=p.underlying,
                    legs=[x.model_copy(update={"qty": total - filled}) for x in p.legs],
                    opened_at=self.history(pid)[-1].at,
                    max_loss=s.max_loss * (total - filled) / total,
                    is_credit=s.is_credit,
                    # Takes a slot unless its filled part is still held, which takes one.
                    counts_as_position=p.id not in held,
                )
            )
        return out

    def pending_closes(self, exclude: str) -> dict[str, int]:
        """Contracts per trade that close orders not yet finished are already handling."""
        unfinished = {State.VALIDATED, State.AWAITING_APPROVAL, State.APPROVED, *WORKING}
        fills = self.fills()
        out: dict[str, int] = {}
        for pid, state in self.states().items():
            if pid == exclude or state not in unfinished:
                continue
            p = self.checked_proposal(pid)
            if p.action is not Action.CLOSE or p.closes is None:
                continue
            first = occ_symbol(p.underlying, p.legs[0])
            done = sum(f.qty for f in fills if f.proposal_id == pid and f.symbol == first)
            out[p.closes] = out.get(p.closes, 0) + p.legs[0].qty - done
        return out

    def entries_on(self, day: date) -> int:
        count = 0
        for row in self.orders():
            if row.to_state is State.SUBMITTED and new_york_date(row.at) == day:
                p = self.checked_proposal(row.proposal_id)
                count += p.action is Action.OPEN
        return count

    # --- equity -------------------------------------------------------------------------

    def high_water_mark(self) -> Decimal | None:
        rows = self.snapshots()
        return rows[-1].high_water_mark if rows else None

    def add_snapshot(
        self,
        at: datetime,
        equity: Decimal,
        cash: Decimal,
        *,
        reset_high: bool = False,
        previous_close: Decimal | None = None,
        first_high: Decimal | None = None,
    ) -> AccountSnapshot:
        """`first_high` is the highest the account was before we started keeping records."""
        before = self.high_water_mark()
        if reset_high:
            high = equity
        elif before is None:
            high = max(equity, first_high or equity)
        else:
            high = max(before, equity)
        row = AccountSnapshot(
            at=at, equity=equity, cash=cash, high_water_mark=high, previous_close=previous_close
        )
        self._append("equity.jsonl", row)
        return row

    def _start_of(self, first_day: date) -> Decimal | None:
        """Equity at the start of a period, taking the highest of everything we know about it.

        That is the last equity recorded before the period, and every "previous close" the
        broker reported during it. The highest is the strictest, so a missed run can't hide a
        loss.
        """
        rows = self.snapshots()
        before = [r.equity for r in rows if new_york_date(r.at) < first_day][-1:]
        closes = [
            r.previous_close
            for r in rows
            if new_york_date(r.at) >= first_day and r.previous_close is not None
        ]
        known = before + closes
        if known:
            return max(known)
        return rows[0].equity if rows else None

    def day_start_equity(self, today: date) -> Decimal | None:
        return self._start_of(today)

    def week_start_equity(self, today: date) -> Decimal | None:
        return self._start_of(today - timedelta(days=today.weekday()))
