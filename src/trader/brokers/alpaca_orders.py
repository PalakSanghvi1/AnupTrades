"""Paper orders at Alpaca. Only the executor uses this. There is no live switch."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

import requests
from alpaca.common.exceptions import APIError
from alpaca.trading.enums import (
    OrderClass,
    OrderSide,
    PositionIntent,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetOrderByIdRequest,
    GetOrdersRequest,
    LimitOrderRequest,
    OptionLegRequest,
)

from trader.brokers.alpaca import NEW_YORK, AlpacaPaper
from trader.brokers.base import BrokerError, OrderRejected
from trader.credentials import AlpacaPaperKeys
from trader.models import BrokerOrder, Event, LegFill, OrderTicket, StockTicket, TicketLeg

Status = Literal["working", "partial", "filled", "cancelled", "rejected"]
STATUSES: dict[str, Status] = {
    **dict.fromkeys(
        (
            "new", "accepted", "pending_new", "accepted_for_bidding", "held", "pending_review",
            "pending_cancel", "pending_replace", "stopped", "suspended", "calculated",
            "done_for_day",
        ),
        "working",
    ),
    "partially_filled": "partial",
    "filled": "filled",
    **dict.fromkeys(("canceled", "expired", "replaced"), "cancelled"),
    "rejected": "rejected",
}  # fmt: skip
EVENTS: dict[str, Literal["assignment", "exercise", "expiration", "stock_trade", "unknown"]] = {
    "OPASN": "assignment",
    # Alpaca's pages use both codes for exercise.
    "OPEXC": "exercise",
    "OPXRC": "exercise",
    "OPEXP": "expiration",
    "OPTRD": "stock_trade",
}
PAGE = 100
MAX_PAGES = 50
# Answers that plainly mean "not accepted". Anything else might have gone through.
REFUSED = (400, 403, 422)


def _value(x: Any) -> str:
    return str(getattr(x, "value", x))


def _whole(x: Any) -> int:
    number = Decimal(str(x or 0))
    if number != int(number):
        raise ValueError("a fraction of a contract")
    return int(number)


def _intent(leg: TicketLeg) -> PositionIntent:
    return PositionIntent(f"{leg.side}_to_{'open' if leg.opening else 'close'}")


class AlpacaPaperTrading(AlpacaPaper):
    @classmethod
    def connect(cls, keys: AlpacaPaperKeys) -> "AlpacaPaperTrading":
        broker = super().connect(keys)
        # The library repeats some failed requests. An order must never be repeated.
        broker._trading._retry = 0
        return broker  # type: ignore[return-value]

    def submit(self, ticket: OrderTicket) -> BrokerOrder:
        return self._place(self._request(ticket), ticket.client_order_id)

    def submit_stock(self, ticket: StockTicket) -> BrokerOrder:
        request = LimitOrderRequest(
            symbol=ticket.symbol,
            qty=ticket.qty,
            side=OrderSide(ticket.side),
            time_in_force=TimeInForce.DAY,
            limit_price=float(ticket.limit_price),
            client_order_id=ticket.client_order_id,
            extended_hours=False,
        )
        return self._place(request, ticket.client_order_id)

    def _place(self, request: LimitOrderRequest, client_order_id: str) -> BrokerOrder:
        try:
            placed = self._trading.submit_order(request)
        except APIError as e:
            if e.status_code in REFUSED:
                raise OrderRejected(f"Alpaca refused the order: {self._why(e)}") from None
            raise BrokerError(f"the order's answer was unclear (HTTP {e.status_code})") from None
        except requests.RequestException as e:
            raise BrokerError(f"lost contact while sending ({type(e).__name__})") from None
        return self._ask("the order just sent", lambda: self._order(placed, client_order_id))

    @staticmethod
    def _why(e: APIError) -> str:
        try:
            text = str(e.message)
        except (AttributeError, KeyError, TypeError, ValueError):
            text = f"HTTP {e.status_code}"
        return "".join(c if c.isprintable() else " " for c in text)[:200]

    @staticmethod
    def _request(ticket: OrderTicket) -> LimitOrderRequest:
        if ticket.limit_price == 0:
            raise BrokerError("an order needs a price")
        common: dict[str, Any] = {
            "qty": ticket.qty,
            "time_in_force": TimeInForce.DAY,
            "client_order_id": ticket.client_order_id,
        }
        if len(ticket.legs) == 1:
            leg = ticket.legs[0]
            if (ticket.limit_price > 0) != (leg.side == "buy"):
                raise BrokerError("the price and the side of the order disagree")
            if leg.side == "sell" and leg.opening:
                raise BrokerError("selling a single option to open would be uncovered")
            return LimitOrderRequest(
                symbol=leg.symbol,
                side=OrderSide(leg.side),
                position_intent=_intent(leg),
                limit_price=float(abs(ticket.limit_price)),
                **common,
            )
        return LimitOrderRequest(
            order_class=OrderClass.MLEG,
            # For several legs: positive means we pay, negative means we receive.
            limit_price=float(ticket.limit_price),
            legs=[
                OptionLegRequest(
                    symbol=leg.symbol,
                    ratio_qty=1,
                    side=OrderSide(leg.side),
                    position_intent=_intent(leg),
                )
                for leg in ticket.legs
            ],
            **common,
        )

    def find_order(self, client_order_id: str) -> BrokerOrder | None:
        try:
            found = self._trading.get_order_by_client_id(client_order_id)
        except APIError as e:
            if e.status_code == 404:
                return None
            raise BrokerError(f"couldn't look up the order (HTTP {e.status_code})") from None
        except requests.RequestException as e:
            raise BrokerError(f"couldn't look up the order ({type(e).__name__})") from None

        def read() -> BrokerOrder:
            # Asked for again by id, because only this form is sure to include each leg.
            whole = self._trading.get_order_by_id(found.id, filter=GetOrderByIdRequest(nested=True))
            return self._order(whole, client_order_id)

        return self._ask("the order", read)

    @staticmethod
    def _order(o: Any, client_order_id: str) -> BrokerOrder:
        if o.client_order_id != client_order_id:
            raise ValueError("a different order")
        parts = o.legs or ([o] if o.symbol else [])
        return BrokerOrder(
            client_order_id=o.client_order_id,
            broker_order_id=str(o.id),
            status=STATUSES[_value(o.status)],
            legs=[
                LegFill(
                    symbol=x.symbol,
                    side="buy" if _value(x.side) == "buy" else "sell",
                    qty=_whole(x.filled_qty),
                    avg_price=None
                    if x.filled_avg_price is None
                    else Decimal(str(x.filled_avg_price)),
                )
                for x in parts
            ],
        )

    def open_orders(self) -> list[BrokerOrder]:
        def read() -> list[BrokerOrder]:
            orders = self._trading.get_orders(
                filter=GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True, limit=500)
            )
            if len(orders) >= 500:
                raise BrokerError("too many open orders to check them all")
            return [self._order(o, o.client_order_id) for o in orders]

        return self._ask("open orders", read)

    def cancel(self, broker_order_id: str) -> None:
        self._ask("the cancellation", lambda: self._trading.cancel_order_by_id(broker_order_id))

    def activities(self, since: date) -> list[Event]:
        return self._ask("account activity", lambda: self._activities(since))

    def _activities(self, since: date) -> list[Event]:
        found: list[Event] = []
        params: dict[str, Any] = {
            "after": since.isoformat(),
            "direction": "asc",
            "page_size": PAGE,
        }
        for _ in range(MAX_PAGES):
            page = self._trading.get("/account/activities", dict(params))
            # Asked for unfiltered, because the exercise code differs between Alpaca's pages.
            found += [
                self._event(x) for x in page if str(x.get("activity_type", "")).startswith("OP")
            ]
            if len(page) < PAGE:
                return found
            params["page_token"] = page[-1]["id"]
        raise ValueError("too many pages of activity")

    @staticmethod
    def _event(x: dict[str, Any]) -> Event:
        day = date.fromisoformat(str(x["date"])[:10])
        return Event(
            id=x["id"],
            at=datetime(day.year, day.month, day.day, tzinfo=NEW_YORK),
            kind=EVENTS.get(x["activity_type"], "unknown"),
            symbol=x["symbol"],
            qty=_whole(x["qty"]),
        )
