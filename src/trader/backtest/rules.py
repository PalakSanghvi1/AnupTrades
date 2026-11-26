"""Rules that pick stocks from what was known each evening. Each matches a written-down idea."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from trader.backtest.history import View


class Rule(Protocol):
    name: str
    direction: Literal["up", "down"]

    def pick(self, view: View, eligible: Sequence[str], n: int) -> list[str]:
        """Up to n symbols, best first, using only what `view` shows."""
        ...


@dataclass(frozen=True)
class RecentLosers:
    """H-001: the stocks that fell most over the last `days` trading days."""

    days: int = 5
    name: str = "recent losers"
    direction: Literal["up", "down"] = "up"

    def pick(self, view: View, eligible: Sequence[str], n: int) -> list[str]:
        moves = []
        for s in eligible:
            closes = view.closes(s, self.days + 1)
            if len(closes) == self.days + 1 and closes[0] > 0:
                moves.append((closes[-1] / closes[0] - 1, s))
        return [s for _, s in sorted(moves)[:n]]


@dataclass(frozen=True)
class Useless:
    """D-001: picks by a scramble of the date and ticker. It can't know anything.

    Each `salt` gives a different scramble, so many can be run to see the spread chance gives.
    """

    salt: str = ""
    name: str = "useless"
    direction: Literal["up", "down"] = "up"

    def pick(self, view: View, eligible: Sequence[str], n: int) -> list[str]:
        def scramble(s: str) -> str:
            return hashlib.sha256(f"{self.salt}{view.today}{s}".encode()).hexdigest()

        return sorted(eligible, key=scramble)[:n]
