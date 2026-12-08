"""The commands that write state: propose, approve, decline, execute, reconcile, halt, resume,
close-stock."""

import argparse
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from trader.brokers.base import BrokerError, TradingBroker
from trader.config import Config
from trader.credentials import alpaca_paper_keys
from trader.execution.executor import Executor, ProposalError
from trader.execution.halts import AGENT_MARKERS, Halts, require_owner
from trader.ledger.lock import state_lock
from trader.ledger.store import Ledger
from trader.models import State
from trader.risk.rules import usd

EXIT_OK = 0
EXIT_REJECTED = 8
EXIT_HALTED = 9

FINISHED = {State.REJECTED, State.EXPIRED, State.DECLINED, State.FILLED, State.CANCELLED}


def connect_trading(config: Config) -> TradingBroker:
    """The only place an adapter that can place orders is created."""
    if config.settings.mode != "paper" or config.settings.broker != "alpaca":
        raise BrokerError("orders are only possible on the Alpaca paper account")
    from trader.brokers.alpaca_orders import AlpacaPaperTrading

    return AlpacaPaperTrading.connect(alpaca_paper_keys())


def who(env: Mapping[str, str] = os.environ) -> str:
    """Who to write down as approving. An agent can only pass on the owner's word."""
    agent = any(env.get(name) for name in AGENT_MARKERS)
    return "owner, recorded by the agent" if agent else "owner"


@contextmanager
def _executor(config: Config, state: Path, companies: object) -> Iterator[Executor]:
    with state_lock(state):
        yield Executor(
            config, connect_trading(config), companies, Ledger(state), Halts(state),
            sleep=time.sleep,
        )  # type: ignore[arg-type]  # fmt: skip


def _id(text: str) -> str:
    """A proposal id, or the path of a file in state/proposals/."""
    return Path(text).stem if text.endswith(".json") else text


def propose(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    pid = _id(args.proposal)
    with _executor(config, state, companies) as ex:
        v = ex.propose(pid)
        current = Ledger(state).states()[pid]
    if not v.allowed:
        print(f"{pid}: REJECTED")
        for name, why in v.failures.items():
            print(f"  - {why}   [{name}]")
        return EXIT_REJECTED
    print(f"{pid}: passed every rule. Now: {current}.")
    if v.structure:
        s = v.structure
        gain = "no fixed maximum" if s.max_gain is None else usd(s.max_gain)
        print(f"  Most you can lose: {usd(s.max_loss)}")
        print(f"  Most you can make: {gain}")
        print(f"  Breakeven at expiry: {' and '.join(usd(b) for b in s.breakevens)}")
    return EXIT_OK


def approve(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    pid = _id(args.proposal)
    with _executor(config, state, companies) as ex:
        ex.approve(pid, by=who())
    print(f"{pid}: approved by {who()}. `trader execute` will check it again and send it.")
    return EXIT_OK


def decline(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    pid = _id(args.proposal)
    with _executor(config, state, companies) as ex:
        ex.decline(pid, by=who())
    print(f"{pid}: declined.")
    return EXIT_OK


def execute(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    with _executor(config, state, companies) as ex:
        result = ex.execute()
    for o in result.outcomes:
        print(f"{o.proposal_id}: {o.state}" + (f" ({o.reason})" if o.reason else ""))
    if result.held_back:
        print(f"Waiting, not sent, until you resume: {', '.join(result.held_back)}")
    if result.halted:
        print(f"HALTED: {result.halted}")
        return EXIT_HALTED
    if not result.outcomes:
        print("Nothing was ready to send.")
    return EXIT_OK


def reconcile(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    with _executor(config, state, companies) as ex:
        r = ex.reconcile()
        halt = Halts(state).active()
    for p in r.problems:
        print(f"MISMATCH: {p}")
    for e in r.new_events:
        print(f"Event: {e.kind} {e.symbol} {e.qty:+}")
    if not r.problems:
        print("Our records match the broker.")
    s = r.snapshot
    print(
        f"Equity {usd(s.equity)}, high {usd(s.high_water_mark)}, "
        f"{s.drawdown_pct:.1f}% below the high"
    )
    if halt:
        print(f"HALTED: {halt}")
        return EXIT_HALTED
    return EXIT_OK


def halt(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    reason = " ".join(args.reason).strip()
    by = who()
    # The halt comes first and needs nothing: no keys, no broker, no lock.
    from datetime import UTC, datetime

    Halts(state).set("manual", reason, by=by, at=datetime.now(UTC))
    print(f"HALTED: {reason}. Nothing trades until you run `trader resume`.")
    with _executor(config, state, companies) as ex:
        ex.halt(reason, by=by)
    print("Any waiting orders were cancelled. Open positions were left alone.")
    return EXIT_OK


def resume(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    from datetime import UTC, datetime

    halts = Halts(state)
    with state_lock(state):
        cleared = halts.resume(at=datetime.now(UTC))
        if args.reset_high:
            account = connect_trading(config).account()
            Ledger(state).add_snapshot(
                datetime.now(UTC), account.equity, account.cash, reset_high=True
            )
            print(f"The high-water mark is now {usd(account.equity)}.")
    print("Nothing was halted." if cleared is None else f"Resumed. The halt was: {cleared}")
    return EXIT_OK


def close_stock(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    """Owner only: close stock left by an assignment or exercise."""
    require_owner("close stock")  # before any key, lock or broker
    with _executor(config, state, companies) as ex:
        row = ex.close_stock(args.symbol, qty=args.qty, limit=args.limit)
        halt = Halts(state).active()
    verb = "Sold" if row.side == "sell" else "Bought back"
    what = "sell" if row.side == "sell" else "buy back"
    print(f"{row.id}: an order to {what} {row.qty} {row.symbol}, limit {usd(row.limit_price)} "
          f"(last trade {usd(row.reference_price)}).")  # fmt: skip
    if row.status == "filled":
        print(f"{verb} all {row.qty} shares at {usd(row.avg_price or 0)} on average.")
    elif row.status in ("working", "partial"):
        print(f"{row.filled_qty} of {row.qty} filled so far. The rest waits until it fills or the "
              "market closes; `trader reconcile` records what happens.")  # fmt: skip
    elif row.status == "submitted" and halt and f"{row.id}:" in halt:
        print("Alpaca has the order, but what filled isn't clear, so trading is halted. Check "
              "Alpaca before doing anything else.")  # fmt: skip
    elif row.status == "submitted":
        print("Whether the order reached Alpaca isn't known, so trading is halted. Check Alpaca "
              "before doing anything else.")  # fmt: skip
    elif row.filled_qty:
        why = f" ({row.reason})" if row.reason else ""
        print(f"{verb} {row.filled_qty} of {row.qty} shares before the order was {row.status}"
              f"{why}. Run it again for the rest.")  # fmt: skip
    else:
        print(f"Not done: {row.status}" + (f" ({row.reason})" if row.reason else ""))
    if halt:
        print(f"Trading is still halted: {halt}. When you're satisfied, run `trader resume`.")
    print("If cloud runs are set up, commit and push state/ so they see this order.")
    if row.status == "submitted":
        return EXIT_HALTED
    return EXIT_OK if row.filled_qty or row.status in ("working", "partial") else EXIT_REJECTED


def proposals(config: Config, args: argparse.Namespace, state: Path, companies: object) -> int:
    ledger = Ledger(state)
    states = ledger.states()
    shown = {p: s for p, s in states.items() if args.all or s not in FINISHED}
    for pid, current in shown.items():
        reason = ledger.history(pid)[-1].reason
        print(f"{pid}: {current}" + (f" ({reason})" if reason else ""))
    for path in sorted((state / "proposals").glob("P-*.json")):
        if path.stem not in states:
            print(f"{path.stem}: written, not checked yet")
            shown[path.stem] = State.PROPOSED
    if not shown:
        print("No proposals are waiting.")
    return EXIT_OK


__all__ = [
    "ProposalError", "approve", "close_stock", "decline", "execute", "halt", "proposals",
    "propose", "reconcile", "resume",
]  # fmt: skip
