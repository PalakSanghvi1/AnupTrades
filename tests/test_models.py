import copy
import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from trader.models import NEXT_STATES, AccountSnapshot, Fill, Order, Position, Proposal, State

# The example from BUILD_PLAN.md section 7.1, with real values in place of "..." and
# one of the three confidence levels.
GOOD = {
    "id": "P-2026-11-23-001",
    "created_at": "2026-11-23T09:41:00-05:00",
    "action": "open",
    "strategy": "debit_spread",
    "underlying": "XYZ",
    "legs": [
        {"side": "buy", "type": "call", "strike": 50, "expiry": "2026-12-18", "qty": 1},
        {"side": "sell", "type": "call", "strike": 55, "expiry": "2026-12-18", "qty": 1},
    ],
    "limit_price": 1.85,
    "thesis": "Plain-language reason for the trade.",
    "expected": {"direction": "up", "move_pct": 4, "by": "2026-12-04"},
    "invalidation": "What would prove the thesis wrong.",
    "exit_plan": {"take_profit": "a", "stop": "b", "time_stop": "2026-12-04"},
    "confidence": "medium",
    "sources": ["kb/companies/XYZ.md", "https://example.com"],
    "plain_summary": {
        "max_loss_usd": 185,
        "max_gain_usd": 315,
        "breakeven": 51.85,
        "needs": "XYZ above 51.85 by Dec 18",
    },
}


def parse(data: dict) -> Proposal:
    return Proposal.model_validate_json(json.dumps(data))


def changed(path: str, value: object) -> dict:
    data = copy.deepcopy(GOOD)
    *parents, last = path.split(".")
    target = data
    for p in parents:
        target = target[int(p)] if p.isdigit() else target[p]
    target[last] = value
    return data


def test_the_plans_example_is_valid():
    p = parse(GOOD)
    assert p.limit_price == Decimal("1.85")  # exact, not a float
    assert p.legs[1].side == "sell"


def test_it_survives_a_round_trip():
    p = parse(GOOD)
    assert Proposal.model_validate_json(p.model_dump_json()) == p


def test_unlimited_gain_and_two_breakevens_are_allowed():
    assert parse(changed("plain_summary.max_gain_usd", None)).plain_summary.max_gain_usd is None
    assert len(parse(changed("plain_summary.breakeven", [45, 60])).plain_summary.breakeven) == 2


@pytest.mark.parametrize("field", sorted(GOOD))
def test_every_field_is_required(field):
    data = copy.deepcopy(GOOD)
    del data[field]
    with pytest.raises(ValidationError, match=field):
        parse(data)


@pytest.mark.parametrize("path", ["surprise", "exit_plan.surprise", "plain_summary.surprise"])
def test_unknown_fields_are_rejected(path):
    with pytest.raises(ValidationError, match="surprise"):
        parse(changed(path, 1))


def test_unknown_leg_fields_are_rejected():
    data = copy.deepcopy(GOOD)
    data["legs"][0]["surprise"] = 1
    with pytest.raises(ValidationError, match="surprise"):
        parse(data)


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        ("id", "P-1"),
        ("id", "../../config/settings"),
        ("id", "P-2026-11-23-001\n"),
        ("created_at", "2026-11-23T09:41:00"),  # no timezone
        ("action", "buy"),
        ("strategy", "naked_call"),
        ("underlying", "xyz"),
        ("underlying", ""),
        ("legs", []),
        ("legs", GOOD["legs"] * 3),
        ("legs", [GOOD["legs"][0], {**GOOD["legs"][0], "side": "sell"}]),  # same contract
        ("limit_price", 0),
        ("limit_price", -1.85),
        ("limit_price", "NaN"),
        ("limit_price", "Infinity"),
        ("thesis", "   "),
        ("invalidation", ""),
        ("exit_plan.stop", ""),
        ("exit_plan.time_stop", "soon"),
        ("expected.direction", "moon"),
        ("expected.move_pct", -4),
        ("confidence", "certain"),
        ("sources", []),
        ("plain_summary.max_loss_usd", 0),
        ("plain_summary.breakeven", [1, 2, 3]),
    ],
)
def test_bad_values_are_rejected(path, bad):
    with pytest.raises(ValidationError):
        parse(changed(path, bad))


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("qty", 0),
        ("qty", -1),
        ("qty", 1.5),
        ("qty", "1"),
        ("strike", 0),
        ("type", "stock"),
        ("side", "short"),
        ("expiry", "2026-13-40"),
    ],
)
def test_bad_legs_are_rejected(field, bad):
    data = copy.deepcopy(GOOD)
    data["legs"][0][field] = bad
    with pytest.raises(ValidationError):
        parse(data)


@pytest.mark.parametrize("action", ["close", "roll", "adjust"])
def test_closing_must_name_the_trade(action):
    with pytest.raises(ValidationError, match="closes"):
        parse(changed("action", action))
    data = {**changed("action", action), "closes": "P-2026-11-20-001"}
    assert parse(data).closes == "P-2026-11-20-001"


@pytest.mark.parametrize("bad", ["P-2026-11-20-001", "nonsense"])
def test_opening_must_not_name_a_trade(bad):
    with pytest.raises(ValidationError):
        parse({**GOOD, "closes": bad})


def test_a_proposal_cannot_be_changed_after_checking():
    with pytest.raises(ValidationError):
        parse(GOOD).limit_price = Decimal(99)


# --- lifecycle --------------------------------------------------------------------------


def order(a: State, b: State, reason: str = "because") -> Order:
    return Order.model_validate_json(
        json.dumps(
            {
                "proposal_id": GOOD["id"],
                "at": GOOD["created_at"],
                "from_state": a,
                "to_state": b,
                "by": "test",
                "reason": reason,
            }
        )
    )


@pytest.mark.parametrize("a", list(State))
@pytest.mark.parametrize("b", list(State))
def test_only_listed_steps_are_possible(a, b):
    if b in NEXT_STATES[a]:
        assert order(a, b).to_state is b
    else:
        with pytest.raises(ValidationError, match="can't become"):
            order(a, b)


@pytest.mark.parametrize("a", [State.PROPOSED, State.VALIDATED, State.AWAITING_APPROVAL])
def test_nothing_is_submitted_without_being_approved(a):
    assert State.SUBMITTED not in NEXT_STATES[a]


def test_a_rejection_needs_a_reason():
    with pytest.raises(ValidationError, match="needs a reason"):
        order(State.PROPOSED, State.REJECTED, reason=" ")


# --- ledger and account -----------------------------------------------------------------


def test_fill_needs_a_pessimistic_price():
    data = {
        "proposal_id": GOOD["id"], "broker_order_id": "abc", "at": GOOD["created_at"],
        "symbol": "XYZ261218C00050000", "side": "buy", "qty": 1, "price": 1.85,
        "pessimistic_price": 1.9,
    }  # fmt: skip
    assert Fill.model_validate_json(json.dumps(data)).pessimistic_price == Decimal("1.9")
    del data["pessimistic_price"]
    with pytest.raises(ValidationError):
        Fill.model_validate_json(json.dumps(data))


def test_a_position_can_be_short_but_not_empty():
    data = {"symbol": "X", "underlying": "XYZ", "asset": "option", "qty": -1, "avg_price": 1}
    assert Position.model_validate_json(json.dumps(data)).qty == -1
    with pytest.raises(ValidationError):
        Position.model_validate_json(json.dumps({**data, "qty": 0}))


def snapshot(equity: float, high: float) -> AccountSnapshot:
    return AccountSnapshot.model_validate_json(
        json.dumps({"at": GOOD["created_at"], "equity": equity, "cash": 1, "high_water_mark": high})
    )


def test_drawdown_is_measured_from_the_high():
    assert snapshot(9540, 10600).drawdown_pct == Decimal(10)
    assert snapshot(10000, 10000).drawdown_pct == 0


def test_equity_above_the_high_water_mark_is_an_error():
    with pytest.raises(ValidationError):
        snapshot(10001, 10000)
