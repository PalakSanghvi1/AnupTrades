"""The Alpaca adapter, against a pretend Alpaca. No network and no keys."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest
import requests
from alpaca.common.enums import BaseURL
from alpaca.common.exceptions import APIError
from pydantic import SecretStr
from requests.adapters import HTTPAdapter

from trader.brokers.alpaca import TIMEOUT_SECONDS, AlpacaPaper
from trader.brokers.base import BrokerError
from trader.credentials import AlpacaPaperKeys

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)  # 10:00 in New York
OCC = "XYZ261218C00050000"


def bars(days, volume=2_000_000):
    start = datetime(2026, 11, 25, 5, 0, tzinfo=UTC)
    return [NS(timestamp=start - timedelta(days=i), volume=volume) for i in range(days)]


class Trading:
    def __init__(self):
        self.is_open = True
        self.acct = dict(
            account_number="PA123", status=NS(value="ACTIVE"), equity="10000", cash="9000.5",
            last_equity="10100",
            options_buying_power="9000", options_trading_level=3, trading_blocked=False,
            account_blocked=False, trade_suspended_by_user=False,
        )  # fmt: skip
        self.held = []
        self.pages = [[self.contract()]]

    @staticmethod
    def contract(**changes):
        base = dict(
            symbol=OCC, underlying_symbol="XYZ", root_symbol="XYZ", type=NS(value="call"),
            strike_price=50.0, expiration_date=date(2026, 12, 18), open_interest="750",
            tradable=True, size="100",
        )  # fmt: skip
        return NS(**{**base, **changes})

    def get_clock(self):
        return NS(timestamp=NOW, is_open=self.is_open, next_open=NOW, next_close=NOW)

    def get_account(self):
        return NS(**self.acct)

    def get_all_positions(self):
        return self.held

    def get_option_contracts(self, request):
        i = int(request.page_token or 0)
        more = str(i + 1) if i + 1 < len(self.pages) else None
        return NS(option_contracts=self.pages[i], next_page_token=more)


class Stocks:
    def __init__(self):
        self.quotes = {"XYZ": NS(bid_price=49.9, ask_price=50.1, timestamp=NOW)}
        self.bars = bars(30)

    def get_stock_latest_quote(self, request):
        return self.quotes

    def get_stock_latest_trade(self, request):
        return {"XYZ": NS(price=49.95, timestamp=NOW)}

    def get_stock_bars(self, request):
        return NS(data={"XYZ": self.bars})


class Options:
    def __init__(self):
        self.snaps = {
            OCC: NS(
                latest_quote=NS(bid_price=1.8, ask_price=1.9, timestamp=NOW),
                implied_volatility=0.3,
                greeks=NS(delta=0.5),
            )
        }
        self.vol = {OCC: [NS(timestamp=datetime(2026, 11, 24, 5, tzinfo=UTC), volume=120.0)]}

    def get_option_chain(self, request):
        return self.snaps

    def get_option_bars(self, request):
        return NS(data=self.vol)


class Actions:
    def __init__(self):
        self.rows = [
            NS(symbol="XYZ", ex_date=date(2027, 1, 22)),
            NS(symbol="XYZ", ex_date=date(2026, 11, 6)),
        ]
        self.asked = []

    def get_corporate_actions(self, request):
        self.asked.append(request)
        return NS(data={"cash_dividends": self.rows} if self.rows else {})


class NewsFeed:
    def get_news(self, request):
        item = NS(created_at=NOW, headline="h", source="s", url=None, symbols=["XYZ"])
        return NS(data={"news": [item]})


@pytest.fixture
def fake():
    return NS(trading=Trading(), stocks=Stocks(), options=Options(), news=NewsFeed(),
              actions=Actions())  # fmt: skip


def broker(fake):
    return AlpacaPaper(fake.trading, fake.stocks, fake.options, fake.news, now=lambda: NOW,
                       actions=fake.actions)  # fmt: skip


def chain(fake):
    return broker(fake).chain("XYZ", date(2026, 12, 16), date(2027, 1, 9))


# --- account ----------------------------------------------------------------------------


def test_connects_to_paper_only_with_a_timeout(monkeypatch):
    sent = []
    monkeypatch.setattr(HTTPAdapter, "send", lambda self, request, **k: sent.append(k["timeout"]))
    b = AlpacaPaper.connect(AlpacaPaperKeys(SecretStr("PK" + "X"), SecretStr("x")))
    assert b._trading._base_url == BaseURL.TRADING_PAPER
    for client in (b._trading, b._stocks, b._options, b._news):
        client._session.get_adapter("https://example.com").send(None, timeout=None)
    assert sent == [TIMEOUT_SECONDS] * 4


def test_it_has_no_way_to_place_an_order():
    public = {n for n in dir(AlpacaPaper) if not n.startswith("_")}
    assert public == {
        "connect", "clock", "account", "positions", "stock_quotes", "last_trades", "average_volume",
        "chain", "news", "trading_days", "equity_closes", "ex_dividends",
    }  # fmt: skip


def test_account(fake):
    a = broker(fake).account()
    assert (a.kind, a.equity, a.cash, a.options_level) == ("paper", 10000, Decimal("9000.5"), 3)
    assert a.can_trade
    assert a.previous_close == Decimal("10100")


def test_a_live_looking_account_is_refused(fake):
    fake.trading.acct["account_number"] = "123456789"
    with pytest.raises(BrokerError, match="paper account"):
        broker(fake).account()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("trading_blocked", True),
        ("account_blocked", True),
        ("trade_suspended_by_user", True),
        ("trading_blocked", None),
        ("status", NS(value="ACCOUNT_UPDATED")),
    ],
)
def test_a_blocked_account_cannot_trade(fake, field, value):
    fake.trading.acct[field] = value
    assert not broker(fake).account().can_trade


@pytest.mark.parametrize("field", ["equity", "options_buying_power", "options_trading_level"])
def test_a_missing_account_number_is_an_error(fake, field):
    fake.trading.acct[field] = None
    with pytest.raises(BrokerError):
        broker(fake).account()


def held(**changes):
    base = dict(symbol=OCC, asset_class=NS(value="us_option"), qty="2", side=NS(value="long"),
                avg_entry_price="1.85")  # fmt: skip
    return NS(**{**base, **changes})


def test_positions(fake):
    fake.trading.held = [
        held(),
        held(qty="-1", side=NS(value="short")),
        held(symbol="XYZ", asset_class=NS(value="us_equity"), qty="100"),
    ]
    long, short, stock = broker(fake).positions()
    assert (long.underlying, long.asset, long.qty) == ("XYZ", "option", 2)
    assert short.qty == -1
    assert (stock.underlying, stock.asset, stock.qty) == ("XYZ", "stock", 100)


@pytest.mark.parametrize("bad", [{"qty": "0.5"}, {"qty": "0"}, {"asset_class": NS(value="crypto")}])
def test_an_unexpected_position_is_an_error(fake, bad):
    fake.trading.held = [held(**bad)]
    with pytest.raises(BrokerError):
        broker(fake).positions()


# --- market data ------------------------------------------------------------------------


def test_stock_quotes(fake):
    q = broker(fake).stock_quotes(["XYZ"])["XYZ"]
    assert (q.bid, q.ask, q.mid) == (Decimal("49.9"), Decimal("50.1"), 50)


def test_a_missing_quote_is_an_error(fake):
    with pytest.raises(BrokerError, match="ABC"):
        broker(fake).stock_quotes(["XYZ", "ABC"])


def test_last_trades(fake):
    assert broker(fake).last_trades(["XYZ"])["XYZ"].price == Decimal("49.95")
    with pytest.raises(BrokerError, match="ABC"):
        broker(fake).last_trades(["ABC"])


def test_todays_unfinished_session_is_not_counted(fake):
    fake.stocks.bars[0].volume = 1
    assert broker(fake).average_volume("XYZ") == 2_000_000
    fake.trading.is_open = False
    assert broker(fake).average_volume("XYZ") < 2_000_000


def test_too_little_history_is_an_error(fake):
    fake.stocks.bars = bars(10)  # nine completed sessions
    with pytest.raises(BrokerError, match="9 days"):
        broker(fake).average_volume("XYZ")


def test_chain(fake):
    (c,) = chain(fake)
    assert (c.underlying, c.type, c.strike, c.expiry) == ("XYZ", "call", 50, date(2026, 12, 18))
    assert (c.open_interest, c.volume) == (750, 120)
    assert c.quote.ask == Decimal("1.9")
    assert c.delta == Decimal("0.5")


def test_chain_reads_every_page(fake):
    fake.trading.pages = [[Trading.contract()], [Trading.contract(strike_price=55.0)]]
    assert len(chain(fake)) == 2


@pytest.mark.parametrize("odd", [{"tradable": False}, {"root_symbol": "XYZ1"}, {"size": "50"}])
def test_chain_skips_odd_contracts(fake, odd):
    fake.trading.pages = [[Trading.contract(**odd)]]
    assert chain(fake) == []


def test_chain_says_so_when_it_does_not_know(fake):
    fake.options.snaps = {}
    fake.trading.pages = [[Trading.contract(open_interest=None)]]
    (c,) = chain(fake)
    assert c.quote is None
    assert c.open_interest is None
    assert c.delta is None


def test_volume_from_another_day_does_not_count(fake):
    fake.options.vol[OCC][0].timestamp -= timedelta(days=1)
    assert chain(fake)[0].volume == 0


def test_news(fake):
    (n,) = broker(fake).news("XYZ", 5)
    assert (n.headline, n.url) == ("h", "")


# --- failures ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        APIError('{"message": "KEY-123 is wrong"}', NS(response=NS(status_code=403))),
        requests.ConnectionError("https://KEY-123@host"),
        requests.Timeout("KEY-123"),
        ValueError("KEY-123"),
    ],
)
@pytest.mark.parametrize("method", ["clock", "account", "positions"])
def test_any_failure_is_a_broker_error_without_details(fake, method, error):
    def fail():
        raise error

    for name in ("get_clock", "get_account", "get_all_positions"):
        setattr(fake.trading, name, fail)
    with pytest.raises(BrokerError) as e:
        getattr(broker(fake), method)()
    assert "KEY-123" not in str(e.value)


def test_equity_closes(fake):
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")  # not the computer's own time zone
    stamps = [datetime(2026, 11, d, tzinfo=ny).timestamp() for d in (26, 27, 30)]
    fake.trading.get = lambda path, params: {"timestamp": stamps, "equity": [0, 10000.5, 10100]}
    closes = broker(fake).equity_closes(date(2026, 11, 1), date(2026, 11, 30))
    assert closes == {date(2026, 11, 27): Decimal("10000.5"), date(2026, 11, 30): Decimal("10100")}


# --- dividends --------------------------------------------------------------------------

YEAR = (date(2025, 11, 1), date(2027, 3, 1))


def test_ex_dividend_dates_are_sorted(fake):
    assert broker(fake).ex_dividends("XYZ", *YEAR) == [date(2026, 11, 6), date(2027, 1, 22)]
    (request,) = fake.actions.asked
    assert request.symbols == ["XYZ"] and [t.value for t in request.types] == ["cash_dividend"]
    # Alpaca filters by the day the dividend is paid, which can be weeks after the ex-date.
    assert request.start == YEAR[0] and request.end >= YEAR[1] + timedelta(days=60)


def test_only_ex_dates_in_the_range_are_returned(fake):
    assert broker(fake).ex_dividends("XYZ", date(2026, 11, 7), date(2027, 1, 21)) == []
    assert broker(fake).ex_dividends("XYZ", date(2026, 11, 6), date(2027, 1, 22)) == [
        date(2026, 11, 6), date(2027, 1, 22),
    ]  # fmt: skip


def test_a_stock_that_pays_none_has_no_dates(fake):
    fake.actions.rows = []
    assert broker(fake).ex_dividends("XYZ", *YEAR) == []


@pytest.mark.parametrize(
    "row", [NS(symbol="ABC", ex_date=date(2027, 1, 22)), NS(symbol="XYZ", ex_date=None)]
)
def test_a_dividend_that_makes_no_sense_is_an_error(fake, row):
    fake.actions.rows = [row]
    with pytest.raises(BrokerError):
        broker(fake).ex_dividends("XYZ", *YEAR)


def test_dividends_that_cant_be_asked_for_are_an_error(fake):
    bare = AlpacaPaper(fake.trading, fake.stocks, fake.options, fake.news, now=lambda: NOW)
    with pytest.raises(BrokerError):
        bare.ex_dividends("XYZ", *YEAR)
