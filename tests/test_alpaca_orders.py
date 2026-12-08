"""The paper order adapter, against a pretend Alpaca. No network, no keys, no real orders."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest
import requests
from alpaca.common.enums import BaseURL
from alpaca.common.exceptions import APIError
from pydantic import SecretStr

from trader.brokers.alpaca import AlpacaPaper
from trader.brokers.alpaca_orders import AlpacaPaperTrading
from trader.brokers.base import BrokerError, OrderRejected
from trader.credentials import AlpacaPaperKeys
from trader.models import OrderTicket, StockTicket, TicketLeg

D = Decimal
PID = "P-2026-11-30-001"
C50, C55 = "AAPL261231C00050000", "AAPL261231C00055000"


def api_error(code, message="no"):
    return APIError(f'{{"code": 1, "message": "{message}"}}', NS(response=NS(status_code=code)))


def placed(**changes):
    base = dict(
        id="11111111-1111-1111-1111-111111111111", client_order_id=PID, status=NS(value="new"),
        symbol=C50, side=NS(value="buy"), qty="1", filled_qty="0", filled_avg_price=None, legs=None,
    )  # fmt: skip
    return NS(**{**base, **changes})


class Trading:
    def __init__(self):
        self.sent, self.answer, self.error, self.pages = [], placed(), None, [[]]
        self.cancelled, self.asked = [], []

    def submit_order(self, request):
        self.sent.append(request)
        if self.error:
            raise self.error
        return self.answer

    def get_order_by_client_id(self, cid):
        if self.error:
            raise self.error
        return self.answer

    def get_order_by_id(self, oid, filter=None):
        assert filter.nested is True
        return self.answer

    def get_orders(self, filter=None):
        assert filter.status.value == "open" and filter.nested is True
        return getattr(self, "open", [])

    def cancel_order_by_id(self, oid):
        self.cancelled.append(oid)

    def get_calendar(self, request):
        return [NS(date=date(2026, 11, 30)), NS(date=date(2026, 12, 1))]

    def get(self, path, params):
        self.asked.append((path, params))
        return self.pages[len(self.asked) - 1]


@pytest.fixture
def api():
    return Trading()


@pytest.fixture
def broker(api):
    return AlpacaPaperTrading(api, None, None, None)


def ticket(price="2.00", qty=1, *legs):
    legs = legs or ((C50, "buy", True),)
    return OrderTicket(
        client_order_id=PID, qty=qty, limit_price=D(price),
        legs=[TicketLeg(symbol=s, side=side, opening=o) for s, side, o in legs],
    )  # fmt: skip


# --- connecting -------------------------------------------------------------------------


def test_it_only_connects_to_paper_and_never_resends():
    b = AlpacaPaperTrading.connect(AlpacaPaperKeys(SecretStr("PK" + "X"), SecretStr("x")))
    assert b._trading._base_url == BaseURL.TRADING_PAPER
    assert b._trading._retry == 0  # the library must not repeat an order by itself


def test_the_read_only_adapter_still_cannot_trade():
    for name in ("submit", "submit_stock", "cancel", "find_order", "activities"):
        assert not hasattr(AlpacaPaper, name)


# --- sending ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "side", "opening", "intent"),
    [
        ("2.00", "buy", True, "buy_to_open"),
        ("-1.95", "sell", False, "sell_to_close"),
        ("2.00", "buy", False, "buy_to_close"),
    ],
)
def test_a_single_option(broker, api, price, side, opening, intent):
    broker.submit(ticket(price, 2, (C50, side, opening)))
    (r,) = api.sent
    assert (r.symbol, r.qty, r.side.value) == (C50, 2, side)
    assert r.limit_price == abs(float(price))  # a single option's price is always positive
    assert (r.type.value, r.time_in_force.value) == ("limit", "day")
    assert r.position_intent.value == intent
    assert r.client_order_id == PID
    assert not r.extended_hours


@pytest.mark.parametrize(("price", "expected"), [("1.05", 1.05), ("-1.06", -1.06)])
def test_a_multi_leg_order_keeps_its_sign(broker, api, price, expected):
    broker.submit(ticket(price, 3, (C50, "buy", True), (C55, "sell", True)))
    (r,) = api.sent
    assert r.limit_price == expected
    assert (r.order_class.value, r.qty, r.symbol) == ("mleg", 3, None)
    assert (r.type.value, r.time_in_force.value) == ("limit", "day")
    assert [(x.symbol, x.side.value, x.ratio_qty, x.position_intent.value) for x in r.legs] == [
        (C50, "buy", 1, "buy_to_open"), (C55, "sell", 1, "sell_to_open"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("price", "side"), [("-2.00", "buy"), ("2.00", "sell"), ("0", "buy"), ("0", "sell")]
)
def test_a_price_that_disagrees_with_the_side_is_never_sent(broker, api, price, side):
    with pytest.raises(BrokerError):
        broker.submit(ticket(price, 1, (C50, side, True)))
    assert api.sent == []


def test_a_single_sold_option_can_never_be_opened(broker, api):
    """That would be a naked call or an uncovered put."""
    with pytest.raises(BrokerError, match="uncovered"):
        broker.submit(ticket("-2.00", 1, (C50, "sell", True)))
    assert api.sent == []


@pytest.mark.parametrize("code", [400, 403, 422])
def test_a_clear_refusal_is_a_rejection(broker, api, code):
    api.error = api_error(code, "insufficient buying power")
    with pytest.raises(OrderRejected, match="insufficient buying power"):
        broker.submit(ticket())


SID = "S-2026-11-30-001"


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_closing_stock_is_a_plain_day_limit_order(broker, api, side):
    api.answer = placed(client_order_id=SID, symbol="AAPL", side=NS(value=side))
    order = broker.submit_stock(
        StockTicket(client_order_id=SID, symbol="AAPL", side=side, qty=100, limit_price=D("19.80"))
    )
    (r,) = api.sent
    assert (r.symbol, r.qty, r.side.value, r.limit_price) == ("AAPL", 100, side, 19.80)
    assert (r.type.value, r.time_in_force.value) == ("limit", "day")
    assert r.client_order_id == SID
    assert not r.extended_hours  # regular hours only
    assert r.position_intent is None and r.order_class is None  # not an option order
    assert order.client_order_id == SID and order.legs[0].symbol == "AAPL"


def test_a_refused_stock_order_is_a_rejection(broker, api):
    api.error = api_error(403, "not allowed")
    with pytest.raises(OrderRejected, match="not allowed"):
        broker.submit_stock(
            StockTicket(client_order_id=SID, symbol="AAPL", side="sell", qty=1, limit_price=D(1))
        )


@pytest.mark.parametrize(
    "error", [api_error(429), api_error(500), api_error(504), requests.Timeout("KEY-123")]
)
def test_anything_unclear_is_not_called_a_rejection(broker, api, error):
    api.error = error
    with pytest.raises(BrokerError) as e:
        broker.submit(ticket())
    assert not isinstance(e.value, OrderRejected)
    assert "KEY-123" not in str(e.value)


# --- reading orders back ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("alpaca", "ours"),
    [
        ("new", "working"), ("accepted", "working"), ("pending_new", "working"),
        ("held", "working"), ("pending_cancel", "working"), ("partially_filled", "partial"),
        ("filled", "filled"), ("canceled", "cancelled"), ("expired", "cancelled"),
        ("rejected", "rejected"),
    ],
)  # fmt: skip
def test_statuses(broker, api, alpaca, ours):
    api.answer = placed(status=NS(value=alpaca))
    assert broker.find_order(PID).status == ours


def test_an_unknown_status_is_an_error(broker, api):
    api.answer = placed(status=NS(value="something_new"))
    with pytest.raises(BrokerError):
        broker.find_order(PID)


def test_every_status_the_library_knows_is_handled(broker, api):
    from alpaca.trading.enums import OrderStatus

    for s in OrderStatus:
        api.answer = placed(status=s)
        assert broker.find_order(PID).status


def test_a_single_fill(broker, api):
    api.answer = placed(status=NS(value="filled"), filled_qty="1", filled_avg_price="1.98")
    (leg,) = broker.find_order(PID).legs
    assert (leg.symbol, leg.side, leg.qty, leg.avg_price) == (C50, "buy", 1, D("1.98"))


def test_fills_for_each_leg(broker, api):
    api.answer = placed(
        status=NS(value="filled"), symbol=None, side=None, filled_qty="1", filled_avg_price="1.01",
        legs=[
            placed(filled_qty="1", filled_avg_price="1.98"),
            placed(symbol=C55, side=NS(value="sell"), filled_qty="1", filled_avg_price="0.97"),
        ],
    )  # fmt: skip
    legs = broker.find_order(PID).legs
    assert [(x.symbol, x.side, x.avg_price) for x in legs] == [
        (C50, "buy", D("1.98")), (C55, "sell", D("0.97")),
    ]  # fmt: skip


def test_a_fractional_fill_is_an_error(broker, api):
    api.answer = placed(filled_qty="0.5", filled_avg_price="1")
    with pytest.raises(BrokerError):
        broker.find_order(PID)


def test_an_order_the_broker_never_got(broker, api):
    api.error = api_error(404)
    assert broker.find_order(PID) is None


@pytest.mark.parametrize("code", [401, 403, 429, 500])
def test_not_being_able_to_look_is_not_the_same_as_missing(broker, api, code):
    api.error = api_error(code)
    with pytest.raises(BrokerError):
        broker.find_order(PID)


def test_an_answer_about_a_different_order_is_an_error(broker, api):
    api.answer = placed(client_order_id="P-2026-11-30-999")
    with pytest.raises(BrokerError):
        broker.find_order(PID)


def test_cancel(broker, api):
    broker.cancel("abc")
    assert api.cancelled == ["abc"]


# --- the calendar and other events ------------------------------------------------------


def test_trading_days(broker):
    days = broker.trading_days(date(2026, 11, 30), date(2026, 12, 1))
    assert days == [date(2026, 11, 30), date(2026, 12, 1)]


def activity(kind, symbol=C50, qty="-1", eid="e1"):
    return {"id": eid, "activity_type": kind, "date": "2026-12-01", "symbol": symbol, "qty": qty}


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("OPASN", "assignment"), ("OPEXC", "exercise"), ("OPXRC", "exercise"),
        ("OPEXP", "expiration"), ("OPTRD", "stock_trade"), ("OPCA", "unknown"), ("OPCSH", "unknown"),
    ],
)  # fmt: skip
def test_events(broker, api, code, kind):
    api.pages = [[activity(code)]]
    (e,) = broker.activities(date(2026, 11, 30))
    assert (e.id, e.kind, e.symbol, e.qty) == ("e1", kind, C50, -1)
    assert e.at == datetime(2026, 12, 1, 5, tzinfo=UTC)  # midnight in New York


def test_events_read_every_page(broker, api):
    api.pages = [
        [activity("OPEXP", eid=f"e{i}") for i in range(100)],
        [activity("OPEXP", eid="last")],
    ]
    assert len(broker.activities(date(2026, 11, 30))) == 101
    assert api.asked[1][1]["page_token"] == "e99"


def test_events_ask_for_every_kind_and_keep_only_options(broker, api):
    api.pages = [
        [activity("FILL"), activity("DIV"), activity("OPXRC", eid="x"), activity("OPCA", eid="c")]
    ]
    found = broker.activities(date(2026, 11, 30))
    assert [(e.id, e.kind) for e in found] == [("x", "exercise"), ("c", "unknown")]
    assert "activity_types" not in api.asked[0][1]


def test_too_many_open_orders_to_check_is_an_error(broker, api):
    api.open = [placed(client_order_id=f"P-2026-11-30-{i:03d}") for i in range(500)]
    with pytest.raises(BrokerError, match="too many"):
        broker.open_orders()


def test_open_orders(broker, api):
    api.open = [placed(), placed(client_order_id="P-2026-11-30-002")]
    assert [o.client_order_id for o in broker.open_orders()] == [PID, "P-2026-11-30-002"]


@pytest.mark.parametrize(
    "bad", [activity("OPEXP", qty="half"), activity("OPEXP", qty="0.5"), {"id": "x", "activity_type": "OPEXP"}]
)  # fmt: skip
def test_a_strange_event_is_an_error(broker, api, bad):
    api.pages = [[bad]]
    with pytest.raises(BrokerError):
        broker.activities(date(2026, 11, 30))
