"""The record of every history test, written before the result is known.

The check and final periods can each be used once per idea, so nobody can keep retrying until
something looks good.
"""

import json
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

PERIODS: dict[str, tuple[date, date | None]] = {
    "explore": (date(2016, 1, 4), date(2025, 9, 30)),
    "check": (date(2025, 10, 1), date(2026, 6, 30)),
    "final": (date(2026, 7, 1), None),  # up to the latest data
}
# Past option prices only start here.
OPTIONS_START = date(2024, 2, 1)
ONCE = {"check", "final"}


class TestRefused(Exception):
    """This test isn't allowed to run."""

    __test__ = False  # not a pytest test


@dataclass(frozen=True)
class Planned:
    idea: str
    period: str
    settings: Mapping[str, Any]


def written_ideas(hypotheses: Path) -> set[str]:
    return set(re.findall(r"^## ([HD]-\d{3}) ", hypotheses.read_text(encoding="utf-8"), re.M))


def _commit(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=root, capture_output=True, text=True, check=True,
        )  # fmt: skip
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


class TestLog:
    __test__ = False  # not a pytest test

    def __init__(self, path: Path, hypotheses: Path) -> None:
        self._path, self._hypotheses = path, hypotheses

    def entries(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        return [json.loads(x) for x in self._path.read_text(encoding="utf-8").splitlines() if x]

    def start(self, plan: Planned, at: datetime) -> int:
        """Write the test down. Returns its number. Refuses tests that break the rules."""
        if plan.period not in PERIODS:
            raise TestRefused(f"no period called {plan.period!r}")
        if plan.idea not in written_ideas(self._hypotheses):
            raise TestRefused(f"{plan.idea} isn't written down in hypotheses.md yet")
        if plan.period in ONCE:
            for e in self.entries():
                if (
                    e["event"] == "started"
                    and e["idea"] == plan.idea
                    and e["period"] == plan.period
                ):
                    raise TestRefused(
                        f"{plan.idea} has already used the {plan.period} period (test {e['test']})"
                    )
        number = 1 + sum(e["event"] == "started" for e in self.entries())
        self._write({
            "event": "started", "test": number, "idea": plan.idea, "period": plan.period,
            "settings": dict(plan.settings), "at": at.isoformat(),
            "commit": _commit(self._path.parents[2]),
        })  # fmt: skip
        return number

    def finish(self, number: int, result: Mapping[str, Any], at: datetime) -> None:
        self._write(
            {"event": "finished", "test": number, "result": dict(result), "at": at.isoformat()}
        )

    def _write(self, entry: Mapping[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, default=str) + "\n")
