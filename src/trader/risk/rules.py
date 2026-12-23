"""One function per rule. Each returns None if the rule is met, or a plain reason if not.

Anything a rule needs but doesn't know counts as not met. A rule stays quiet only when a
different rule already reports the same gap (for example, a leg that isn't listed).
"""

from collections.abc import Callable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

from trader.data.screen import contract_problems, universe_problem
from trader.models import Action, Contract, Leg, Proposal, Strategy
from trader.risk import ceilings
from trader.risk.context import NEW_YORK, Context, OpenTrade
from trader.risk.structure import Structure, Unclassifiable, analyze

Rule = Callable[[Proposal, Context], str | None]

CENT = Decimal("0.01")
NICKEL = Decimal("0.05")


# --- helpers ----------------------------------------------------------------------------


def usd(value: Decimal) -> str:
    return f"${value:,.2f}"


def structure_of(p: Proposal) -> Structure | None:
    try:
        return analyze(p.strategy, p.legs, p.limit_price)
    except Unclassifiable:
        return None


def limit_usd(section: object, name: str, base: Decimal) -> Decimal:
    """A limit in dollars, whether the config gives it in dollars or as a percent of `base`."""
    in_usd = getattr(section, f"{name}_usd", None)
    if in_usd is not None:
        return Decimal(str(in_usd))
    return base * Decimal(str(getattr(section, f"{name}_pct"))) / 100


def found_legs(p: Proposal, c: Context) -> list[tuple[Leg, Contract]] | None:
    """Each leg with its option, or None if any isn't listed."""
    pairs = [(leg, c.find(leg)) for leg in p.legs]
    return [(a, b) for a, b in pairs if b is not None] if all(b for _, b in pairs) else None


def trade_being_closed(p: Proposal, c: Context) -> OpenTrade | None:
    return next((t for t in c.open_trades if t.id == p.closes), None)


def receives_money(p: Proposal, c: Context) -> bool | None:
    """Whether this order takes money in (True) or pays it out (False)."""
    if p.action is Action.CLOSE:
        t = trade_being_closed(p, c)
        if t is None:
            return None
        # An assignment can leave part of a spread. Selling what's left brings money in and
        # buying it back costs money, whichever way the whole trade went.
        sides = {x.side for x in p.legs}
        return sides == {"sell"} if len(sides) == 1 else not t.is_credit
    s = structure_of(p)
    return None if s is None else s.is_credit


def natural_price(p: Proposal, c: Context) -> Decimal | None:
    """What the order would cost, or bring in, right now at the worst side of every quote."""
    pairs, credit = found_legs(p, c), receives_money(p, c)
    if pairs is None or credit is None:
        return None
    total = Decimal(0)  # positive means we pay
    for leg, option in pairs:
        if option.quote is None:
            return None
        total += option.quote.ask if leg.side == "buy" else -option.quote.bid
    return -total if credit else total


def at_risk(c: Context) -> Sequence[OpenTrade]:
    """Trades we hold plus orders that may still fill."""
    return [*c.open_trades, *c.working_trades]


# --- the moment -------------------------------------------------------------------------


def market_open(p: Proposal, c: Context) -> str | None:
    return None if c.clock.is_open else "the market is closed"


def no_halt(p: Proposal, c: Context) -> str | None:
    return None if c.halt is None else f"a halt is active: {c.halt}"


def halt_allows_closes(p: Proposal, c: Context) -> str | None:
    """During a drawdown halt a trade may still be closed. Any other halt blocks it."""
    if c.halt is None and not c.halt_kinds:
        return None
    if c.halt_kinds and c.halt_kinds <= ceilings.CLOSES_ALLOWED_DURING:
        return None
    return f"a halt is active that blocks closing too: {c.halt}"


def paper_only(p: Proposal, c: Context) -> str | None:
    if c.config.settings.mode == "paper" and c.account.kind == "paper":
        return None
    return "only paper trading is switched on"


def account_can_trade(p: Proposal, c: Context) -> str | None:
    return None if c.account.can_trade else "the broker has blocked trading on this account"


def proposal_fresh(p: Proposal, c: Context) -> str | None:
    age = (c.now - p.created_at).total_seconds()
    ttl = c.config.settings.approval.proposal_ttl_minutes
    if age < -60:
        return "the proposal is dated in the future"
    return None if age <= ttl * 60 else f"the proposal is more than {ttl} minutes old"


def order_type(p: Proposal, c: Context) -> str | None:
    allowed = set(c.config.risk.orders.option_order_types)
    ok = "limit" in allowed and allowed <= ceilings.OPTION_ORDER_TYPES
    return None if ok else "only limit orders are allowed for options"


# --- what is being traded ---------------------------------------------------------------


def strategy_allowed(p: Proposal, c: Context) -> str | None:
    r = c.config.risk
    forbidden = ceilings.ALWAYS_FORBIDDEN | set(r.strategies_forbidden)
    if p.strategy in r.strategies_allowed and p.strategy not in forbidden:
        return None
    return f"{p.strategy} is not an allowed strategy"


def structure_known(p: Proposal, c: Context) -> str | None:
    try:
        analyze(p.strategy, p.legs, p.limit_price)
    except Unclassifiable as e:
        return f"the maximum loss can't be worked out: {e}"
    return None


def options_level(p: Proposal, c: Context) -> str | None:
    needed = 2 if p.strategy in (Strategy.LONG_CALL, Strategy.LONG_PUT) else 3
    if c.account.options_level >= needed:
        return None
    return f"{p.strategy} needs options level {needed}; the account has {c.account.options_level}"


def in_universe(p: Proposal, c: Context) -> str | None:
    problem = universe_problem(p.underlying, c.config.universe)
    return None if problem is None else f"{p.underlying}: {problem}"


def underlying_volume(p: Proposal, c: Context) -> str | None:
    least = c.config.risk.liquidity.min_underlying_avg_volume
    if c.average_volume is not None and c.average_volume >= least:
        return None
    return f"{p.underlying} must trade at least {least:,} shares a day"


def legs_listed(p: Proposal, c: Context) -> str | None:
    missing = [f"{x.strike} {x.type} {x.expiry}" for x in p.legs if c.find(x) is None]
    return f"not a tradable option: {', '.join(missing)}" if missing else None


def legs_liquid(p: Proposal, c: Context) -> str | None:
    bad = []
    for leg in p.legs:
        option = c.find(leg)
        misses = contract_problems(option, c.config.risk.liquidity) if option else []
        if misses:
            bad.append(f"{leg.strike} {leg.type} ({', '.join(misses)})")
    return f"too hard to trade: {'; '.join(bad)}" if bad else None


def quotes_fresh(p: Proposal, c: Context) -> str | None:
    limit = c.config.risk.orders.max_quote_age_seconds
    for leg in p.legs:
        option = c.find(leg)
        if option and (option.quote is None or not option.quote.is_fresh(c.now, limit)):
            return f"the quote for {leg.strike} {leg.type} is missing or over {limit} seconds old"
    return None


def expiry_in_range(p: Proposal, c: Context) -> str | None:
    low, high = c.config.risk.timing.entry_dte_range
    for leg in p.legs:
        days = (leg.expiry - c.today).days
        if not low <= days <= high:
            return f"expires in {days} days; the allowed range is {low} to {high}"
    return None


# --- price ------------------------------------------------------------------------------


def price_in_cents(p: Proposal, c: Context) -> str | None:
    return None if p.limit_price % CENT == 0 else "the limit price must be in whole cents"


def price_current(p: Proposal, c: Context) -> str | None:
    now, credit = natural_price(p, c), receives_money(p, c)
    if now is None:
        return None
    if credit and now < p.limit_price:
        return f"the market now pays {usd(now)}, less than the limit of {usd(p.limit_price)}"
    if not credit and now > p.limit_price:
        return f"the market now costs {usd(now)}, more than the limit of {usd(p.limit_price)}"
    return None


def price_not_far(p: Proposal, c: Context) -> str | None:
    """Catch a mistyped limit that gives away far more than the market asks for."""
    now, credit = natural_price(p, c), receives_money(p, c)
    if now is None:
        return None
    room = abs(now) * ceilings.MAX_LIMIT_FROM_MARKET_PCT / 100 + NICKEL
    if credit and p.limit_price < now - room:
        return f"the limit of {usd(p.limit_price)} is far below the market's {usd(now)}"
    if not credit and p.limit_price > now + room:
        return f"the limit of {usd(p.limit_price)} is far above the market's {usd(now)}"
    return None


def summary_matches(p: Proposal, c: Context) -> str | None:
    """The owner must be shown the real maximum loss."""
    s = structure_of(p)
    if s is None or abs(p.plain_summary.max_loss_usd - s.max_loss) <= 1:
        return None
    return (
        f"the summary says the most you can lose is {usd(p.plain_summary.max_loss_usd)}, "
        f"but it is {usd(s.max_loss)}"
    )


# --- size -------------------------------------------------------------------------------


def max_loss_per_trade(p: Proposal, c: Context) -> str | None:
    s = structure_of(p)
    if s is None:
        return None
    limit = limit_usd(c.config.risk.per_trade, "max_loss", c.account.equity)
    if s.max_loss <= limit:
        return None
    return f"could lose {usd(s.max_loss)}; the limit per trade is {usd(limit)}"


def max_open_positions(p: Proposal, c: Context) -> str | None:
    limit = c.config.risk.portfolio.max_open_positions
    count = sum(t.counts_as_position for t in at_risk(c))
    return (
        None if count + 1 <= limit else f"{count} trades are open or waiting; the limit is {limit}"
    )


def max_total_risk(p: Proposal, c: Context) -> str | None:
    s = structure_of(p)
    if s is None:
        return None
    limit = limit_usd(c.config.risk.portfolio, "max_total_risk", c.account.equity)
    # Stock held after an assignment can fall too, so it counts in full.
    stock = sum(c.stock_value.values(), Decimal(0))
    total = sum((t.max_loss for t in at_risk(c)), s.max_loss + stock)
    if total <= limit:
        return None
    return f"all trades together could lose {usd(total)}; the limit is {usd(limit)}"


def ticker_exposure(p: Proposal, c: Context) -> str | None:
    s = structure_of(p)
    if s is None:
        return None
    limit = limit_usd(c.config.risk.portfolio, "max_per_ticker_exposure", c.account.equity)
    same = sum((t.max_loss for t in at_risk(c) if t.underlying == p.underlying), s.max_loss)
    total = same + c.stock_value.get(p.underlying, Decimal(0))
    if total <= limit:
        return None
    return f"{usd(total)} would be riding on {p.underlying}; the limit is {usd(limit)}"


def max_new_entries(p: Proposal, c: Context) -> str | None:
    limit = c.config.risk.portfolio.max_new_entries_per_day
    if c.entries_today + 1 <= limit:
        return None
    return f"{c.entries_today} trades were opened today; the limit is {limit}"


def enough_cash(p: Proposal, c: Context) -> str | None:
    """Every dollar at risk must be covered by cash, so nothing is ever borrowed."""
    s = structure_of(p)
    if s is None:
        return None
    reserved = sum((t.max_loss for t in c.working_trades), Decimal(0))
    free = min(c.account.cash, c.account.options_buying_power) - reserved
    if s.max_loss <= free:
        return None
    return f"needs {usd(s.max_loss)} but only {usd(free)} is free"


# --- losses -----------------------------------------------------------------------------


def _loss(p: Proposal, c: Context, start: Decimal | None, name: str, period: str) -> str | None:
    if start is None or start <= 0:
        return f"the starting value for {period} isn't known; run `trader reconcile`"
    loss = start - c.account.equity
    limit = limit_usd(c.config.risk.account, name, start)
    if loss < limit:
        return None
    return f"down {usd(loss)} {period}; new trades stop at {usd(limit)}"


def daily_loss(p: Proposal, c: Context) -> str | None:
    return _loss(p, c, c.day_start_equity, "daily_loss_halt", "today")


def weekly_loss(p: Proposal, c: Context) -> str | None:
    return _loss(p, c, c.week_start_equity, "weekly_loss_halt", "this week")


def drawdown(p: Proposal, c: Context) -> str | None:
    return _loss(p, c, c.high_water_mark, "max_drawdown_halt", "from the account's high")


# --- time -------------------------------------------------------------------------------


def time_stop_ok(p: Proposal, c: Context) -> str | None:
    stop = p.exit_plan.time_stop
    later = [d for d in c.trading_days if d > c.today]
    allowed = later[: ceilings.MAX_HOLD_TRADING_DAYS]
    if stop not in allowed:
        return (
            f"the time stop must be a trading day from tomorrow up to "
            f"{ceilings.MAX_HOLD_TRADING_DAYS} trading days away"
        )
    last = min(x.expiry for x in p.legs) - timedelta(
        days=c.config.risk.timing.close_before_expiry_days
    )
    return None if stop <= last else f"the time stop must be on or before {last}, before expiry"


def _reliable(day: date, c: Context) -> bool:
    """Whether a company could really report that day. Estimates sometimes land on holidays."""
    if c.trading_days and day <= c.trading_days[-1]:
        return day in c.trading_days
    return day.weekday() < 5


def earnings_clear(p: Proposal, c: Context) -> str | None:
    if c.config.risk.timing.hold_through_earnings:
        return None
    facts = c.earnings
    if facts is None or facts.symbol != p.underlying or facts.next_earnings is None:
        return f"the next earnings date for {p.underlying} isn't known"
    margin = (
        ceilings.EARNINGS_MARGIN_DAYS
        if _reliable(facts.next_earnings, c)
        else ceilings.UNRELIABLE_EARNINGS_MARGIN_DAYS
    )
    if facts.next_earnings > p.exit_plan.time_stop + timedelta(days=margin):
        return None
    return f"earnings are expected around {facts.next_earnings}, too close to the planned exit"


def dividend_clear(p: Proposal, c: Context) -> str | None:
    """Whoever bought a call we sold may take our shares just before a dividend, to collect it."""
    if not any(x.side == "sell" and x.type == "call" for x in p.legs):
        return None
    if c.ex_dividends is None:
        return f"dividend dates for {p.underlying} aren't known, and this trade sells a call"
    until = p.exit_plan.time_stop + timedelta(days=ceilings.DIVIDEND_MARGIN_DAYS)
    past = sorted(d for d in c.ex_dividends if d <= c.today)
    ahead = sorted(d for d in c.ex_dividends if d > c.today)
    if ahead and ahead[0] <= until:
        return f"{p.underlying} goes ex-dividend on {ahead[0]}, and this trade sells a call"
    if not past:
        return None  # it pays none, or its first is far enough off
    if len(past) == 1:
        return (
            f"when {p.underlying}'s next dividend is due isn't known, and this trade sells a call"
        )
    # The next one could still be unannounced, and one announced for later may be a special. So
    # expect one after the shortest gap of the past year.
    due = past[-1] + min(b - a for a, b in pairwise(past))
    if due > until:
        return None
    return (
        f"{p.underlying}'s next ex-dividend date isn't announced but is due around {due}, and "
        "this trade sells a call"
    )


# --- closing ----------------------------------------------------------------------------


def closes_a_trade(p: Proposal, c: Context) -> str | None:
    """The order must undo the same part of every leg, so no sold leg is left uncovered."""
    t = trade_being_closed(p, c)
    if t is None or t.underlying != p.underlying or t.strategy != p.strategy:
        return f"{p.closes} is not an open {p.strategy} in {p.underlying}"
    held = {(x.type, x.strike, x.expiry): x for x in t.legs}
    closing = {(x.type, x.strike, x.expiry): x for x in p.legs}
    if held.keys() != closing.keys():
        return "a close must include every leg of the trade, and nothing else"
    if len({x.qty for x in p.legs}) != 1:
        return "every leg must close the same quantity"
    for key, x in closing.items():
        if x.side == held[key].side:
            return "a close must do the opposite of the trade it closes"
        free = held[key].qty - c.closing.get(t.id, 0)
        if x.qty > free:
            return f"only {free} are open and not already being closed"
    return None


def not_same_day(p: Proposal, c: Context) -> str | None:
    t = trade_being_closed(p, c)
    if t is None or c.config.risk.timing.same_day_round_trips:
        return None
    if t.opened_at.astimezone(NEW_YORK).date() < c.today:
        return None
    return "this trade was opened today, and same-day round trips are off"


# --- which rules apply ------------------------------------------------------------------

ENTRY_RULES: tuple[Rule, ...] = (
    market_open,
    no_halt,
    paper_only,
    account_can_trade,
    proposal_fresh,
    order_type,
    strategy_allowed,
    structure_known,
    options_level,
    in_universe,
    underlying_volume,
    legs_listed,
    legs_liquid,
    quotes_fresh,
    expiry_in_range,
    price_in_cents,
    price_current,
    price_not_far,
    summary_matches,
    max_loss_per_trade,
    max_open_positions,
    max_total_risk,
    ticker_exposure,
    max_new_entries,
    enough_cash,
    daily_loss,
    weekly_loss,
    drawdown,
    time_stop_ok,
    earnings_clear,
    dividend_clear,
)

# A close reduces risk, so it skips the entry limits but never the quote checks.
CLOSE_RULES: tuple[Rule, ...] = (
    market_open,
    halt_allows_closes,
    paper_only,
    account_can_trade,
    proposal_fresh,
    order_type,
    closes_a_trade,
    not_same_day,
    legs_listed,
    quotes_fresh,
    price_in_cents,
    price_current,
    price_not_far,
)
