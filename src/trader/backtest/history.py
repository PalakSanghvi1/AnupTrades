"""Daily prices, and a view that only shows what was known on a given day."""

from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date


class LookAhead(Exception):
    """A rule asked for data from after the day it is deciding on."""


@dataclass(frozen=True)
class Bar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float


class Store:
    """Daily bars by symbol, oldest first."""

    def __init__(self, bars: Mapping[str, Iterable[Bar]]) -> None:
        self._bars = {s: sorted(b, key=lambda x: x.day) for s, b in bars.items()}
        self._days = {s: [x.day for x in b] for s, b in self._bars.items()}

    @property
    def symbols(self) -> list[str]:
        return sorted(self._bars)

    def trading_days(self, symbol: str = "SPY") -> list[date]:
        return list(self._days[symbol])

    def bar(self, symbol: str, day: date) -> Bar | None:
        days = self._days.get(symbol, [])
        i = bisect_right(days, day) - 1
        return self._bars[symbol][i] if i >= 0 and days[i] == day else None

    def upto(self, symbol: str, day: date) -> Sequence[Bar]:
        days = self._days.get(symbol, [])
        return self._bars.get(symbol, [])[: bisect_right(days, day)]

    def cut(self, day: date) -> "Store":
        """A copy with nothing after `day`, as if it were that evening."""
        return Store({s: self.upto(s, day) for s in self._bars})


class View:
    """What a rule may see when deciding on `today`, after the close."""

    def __init__(self, store: Store, today: date) -> None:
        self._store, self.today = store, today

    def _check(self, day: date) -> None:
        if day > self.today:
            raise LookAhead(f"asked for {day} while deciding on {self.today}")

    def closes(self, symbol: str, n: int) -> list[float]:
        """The last n closes up to today. Fewer if there isn't enough history."""
        return [b.close for b in self._store.upto(symbol, self.today)[-n:]]

    def bars(self, symbol: str, n: int) -> list[Bar]:
        return list(self._store.upto(symbol, self.today)[-n:])

    def close_on(self, symbol: str, day: date) -> float | None:
        self._check(day)
        b = self._store.bar(symbol, day)
        return None if b is None else b.close

    def average_volume(self, symbol: str, n: int = 20) -> float | None:
        recent = self._store.upto(symbol, self.today)[-n:]
        return sum(b.volume for b in recent) / n if len(recent) == n else None
