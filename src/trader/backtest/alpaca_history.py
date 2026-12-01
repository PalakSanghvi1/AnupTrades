"""Past prices from Alpaca, saved on disk so each is downloaded once. Reading only."""

import csv
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import OptionHistoricalDataClient, StockHistoricalDataClient
from alpaca.data.requests import OptionBarsRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus
from alpaca.trading.requests import GetOptionContractsRequest

from trader.backtest.history import Bar, Store
from trader.backtest.options_sim import Listed, OptionBar
from trader.backtest.weekly import Minute
from trader.brokers.alpaca import DATA_DELAY, _TimeoutAdapter
from trader.credentials import AlpacaPaperKeys

NEW_YORK = ZoneInfo("America/New_York")
STOCKS_FROM = date(2016, 1, 1)
MAX_PAGES = 30


def _ny(ts: datetime) -> date:
    return ts.astimezone(NEW_YORK).date()


class AlpacaHistory:
    def __init__(self, keys: AlpacaPaperKeys, cache: Path) -> None:
        pair = (keys.key_id.get_secret_value(), keys.secret_key.get_secret_value())
        self._stocks = StockHistoricalDataClient(*pair)
        self._options = OptionHistoricalDataClient(*pair)
        self._trading = TradingClient(*pair, paper=True)
        for c in (self._stocks, self._options, self._trading):
            c._session.mount("https://", _TimeoutAdapter())
        self._cache = cache

    # --- stocks -------------------------------------------------------------------------

    def stocks(self, symbols: Sequence[str], *, refresh: bool = False, raw: bool = False) -> Store:
        """Adjusted prices for returns, or `raw` prices as they traded that day."""
        folder = self._cache / ("stocks-raw" if raw else "stocks")
        folder.mkdir(parents=True, exist_ok=True)
        today = datetime.now(UTC).date()
        stale = (datetime.now(UTC) - timedelta(hours=20)).timestamp()
        missing = [
            s
            for s in symbols
            if refresh
            or not (folder / f"{s}.csv").exists()
            or (folder / f"{s}.csv").stat().st_mtime < stale
        ]
        if missing:
            request = StockBarsRequest(
                symbol_or_symbols=missing,
                timeframe=TimeFrame.Day,
                start=datetime(STOCKS_FROM.year, 1, 1, tzinfo=UTC),
                end=datetime.now(UTC) - DATA_DELAY,
                feed=DataFeed.SIP,
                # Adjusted for splits and dividends, so returns are fair; raw for strikes.
                adjustment=Adjustment.RAW if raw else Adjustment.ALL,
            )
            data = self._stocks.get_stock_bars(request).data
            for s in missing:
                rows = [
                    (_ny(b.timestamp), b.open, b.high, b.low, b.close, b.volume)
                    for b in data.get(s, [])
                    if _ny(b.timestamp) < today  # today's bar isn't finished
                ]
                with (folder / f"{s}.csv").open("w", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerows(rows)
        bars = {}
        for s in symbols:
            with (folder / f"{s}.csv").open(encoding="utf-8") as f:
                bars[s] = [
                    Bar(date.fromisoformat(r[0]), *(float(x) for x in r[1:6]))
                    for r in csv.reader(f)
                ]
        return Store(bars)

    # --- options ------------------------------------------------------------------------

    def contracts(self, underlying: str, first: date, last: date) -> list[Listed]:
        found: list[Listed] = []
        month = date(first.year, first.month, 1)
        while month <= last:
            found += self._month(underlying, month)
            month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
        return [c for c in found if first <= c.expiry <= last]

    def _month(self, underlying: str, month: date) -> list[Listed]:
        path = self._cache / "contracts" / f"{underlying}-{month:%Y-%m}.json"
        if path.exists():
            return [
                Listed(x[0], x[1], x[2], date.fromisoformat(x[3]))
                for x in json.loads(path.read_text())
            ]
        end = date(month.year + month.month // 12, month.month % 12 + 1, 1) - timedelta(days=1)
        rows: list[Any] = []
        for status in (AssetStatus.INACTIVE, AssetStatus.ACTIVE):
            token = None
            for _ in range(MAX_PAGES):
                page = self._trading.get_option_contracts(
                    GetOptionContractsRequest(
                        underlying_symbols=[underlying], status=status, expiration_date_gte=month,
                        expiration_date_lte=end, limit=1000, page_token=token,
                    )
                )  # fmt: skip
                rows += [
                    [
                        c.symbol,
                        str(getattr(c.type, "value", c.type)),
                        float(c.strike_price),
                        str(c.expiration_date),
                    ]
                    for c in page.option_contracts or []
                    if c.root_symbol == underlying and str(c.size) == "100"
                ]
                token = page.next_page_token
                if not token:
                    break
        if month < datetime.now(UTC).date().replace(day=1):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(rows))
        return [Listed(x[0], x[1], x[2], date.fromisoformat(x[3])) for x in rows]

    def daily(self, symbol: str, first: date, last: date) -> Mapping[date, OptionBar]:
        path = self._cache / "options" / f"{symbol}.json"
        stored: dict[str, list[float]] = json.loads(path.read_text()) if path.exists() else {}
        days = {date.fromisoformat(d) for d in stored}
        if not days or min(days) > first or max(days) < last:
            request = OptionBarsRequest(
                symbol_or_symbols=symbol,
                timeframe=TimeFrame.Day,
                start=datetime(first.year, first.month, first.day, tzinfo=NEW_YORK),
                end=min(
                    datetime(last.year, last.month, last.day, tzinfo=NEW_YORK) + timedelta(days=1),
                    datetime.now(UTC) - DATA_DELAY,
                ),
            )
            for b in self._options.get_option_bars(request).data.get(symbol, []):
                stored[str(_ny(b.timestamp))] = [float(b.vwap or b.close), float(b.volume)]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(stored))
        return {
            date.fromisoformat(d): OptionBar(date.fromisoformat(d), v[0], v[1])
            for d, v in stored.items()
            if first <= date.fromisoformat(d) <= last
        }

    # --- the weekly option study ---------------------------------------------------------

    BATCH = 100

    def _day_cache(self, kind: str, day: date) -> tuple[Path, dict[str, Any]]:
        path = self._cache / kind / f"{day}.json"
        return path, (json.loads(path.read_text()) if path.exists() else {})

    def _missing(self, kind: str, symbols: Sequence[str], day: date) -> tuple[Path, dict, list]:
        path, stored = self._day_cache(kind, day)
        return path, stored, [s for s in dict.fromkeys(symbols) if s not in stored]

    @staticmethod
    def _span(day: date, start: time, end: time) -> tuple[datetime, datetime]:
        return (
            datetime.combine(day, start, tzinfo=NEW_YORK),
            datetime.combine(day, end, tzinfo=NEW_YORK),
        )

    def option_volume(self, symbols: Sequence[str], day: date) -> Mapping[str, float]:
        path, stored, missing = self._missing("options-volume", symbols, day)
        for i in range(0, len(missing), self.BATCH):
            batch = missing[i : i + self.BATCH]
            start, end = self._span(day, time(0, 0), time(23, 59))
            data = self._options.get_option_bars(
                OptionBarsRequest(
                    symbol_or_symbols=batch, timeframe=TimeFrame.Day, start=start, end=end
                )
            ).data
            for sym in batch:
                stored[sym] = sum(
                    float(b.volume) for b in data.get(sym, []) if _ny(b.timestamp) == day
                )
        if missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(stored))
        return {s: stored[s] for s in symbols}

    def _minutes(
        self, kind: str, symbols: Sequence[str], day: date, fetch: Any
    ) -> dict[str, list[Minute]]:
        path, stored, missing = self._missing(kind, symbols, day)
        for i in range(0, len(missing), self.BATCH):
            batch = missing[i : i + self.BATCH]
            data = fetch(batch)
            for sym in batch:
                stored[sym] = [
                    [
                        b.timestamp.astimezone(NEW_YORK).strftime("%H:%M"),
                        float(b.vwap or b.close),
                        float(b.volume),
                    ]
                    for b in data.get(sym, [])
                    if _ny(b.timestamp) == day
                ]
        if missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(stored))
        return {s: [Minute(time.fromisoformat(t), v, q) for t, v, q in stored[s]] for s in symbols}

    def option_minutes(self, symbols: Sequence[str], day: date) -> Mapping[str, list[Minute]]:
        start, end = self._span(day, time(9, 30), time(16, 0))

        def fetch(batch: list[str]) -> Any:
            return self._options.get_option_bars(
                OptionBarsRequest(
                    symbol_or_symbols=batch, timeframe=TimeFrame.Minute, start=start, end=end
                )
            ).data

        return self._minutes("options-minutes", symbols, day, fetch)

    def stock_minutes(self, symbols: Sequence[str], day: date) -> Mapping[str, list[Minute]]:
        """Only the last half hour, which is all the study uses. Raw prices, as traded."""
        start, end = self._span(day, time(15, 30), time(16, 0))

        def fetch(batch: list[str]) -> Any:
            return self._stocks.get_stock_bars(
                StockBarsRequest(
                    symbol_or_symbols=batch, timeframe=TimeFrame.Minute, start=start, end=end,
                    feed=DataFeed.SIP, adjustment=Adjustment.RAW,
                )
            ).data  # fmt: skip

        return self._minutes("stocks-close-minutes", symbols, day, fetch)
