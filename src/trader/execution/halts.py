"""The kill switch. While state/halt.json exists, nothing trades. Only the owner clears it."""

import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from trader.risk import ceilings

# Claude Code marks the shells it runs with one of these.
AGENT_MARKERS = ("CLAUDECODE", "CLAUDE_CODE_REMOTE")


class NotOwner(Exception):
    """Only the owner may do this, from their own terminal."""


def require_owner(what: str, env: Mapping[str, str] = os.environ) -> None:
    """Refuse when an agent's shell is running this. The guard hook blocks it as well."""
    # Present at all counts, so blanking a marker (CLAUDECODE= ...) doesn't get past.
    if any(name in env for name in AGENT_MARKERS) or env.get("TRADER_ROLE") == "trader":
        raise NotOwner(f"only the owner can {what}, from their own terminal")


class Halts:
    def __init__(self, state: Path) -> None:
        self._path = state / "halt.json"
        self._history = state / "halts.jsonl"

    def active(self) -> str | None:
        """Why trading is halted, or None. A file that can't be read still halts."""
        if not self._path.exists():
            return None
        try:
            reasons = json.loads(self._path.read_text(encoding="utf-8"))["reasons"]
            text = "; ".join(str(r["reason"]) for r in reasons)
        except (OSError, ValueError, KeyError, TypeError):
            return "state/halt.json exists but can't be read"
        return text or "no reason given"

    def kinds(self) -> frozenset[str]:
        """What kinds of halt are active. Anything unreadable counts as its own kind."""
        if not self._path.exists():
            return frozenset()
        try:
            reasons = json.loads(self._path.read_text(encoding="utf-8"))["reasons"]
            found = frozenset(str(r.get("kind") or "unknown") for r in reasons)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return frozenset({"unreadable"})
        return found or frozenset({"unknown"})

    def allows_closes(self) -> bool:
        """Whether a close that only reduces risk may go out. True when not halted at all."""
        return self.kinds() <= ceilings.CLOSES_ALLOWED_DURING

    def set(self, kind: str, reason: str, *, by: str, at: datetime) -> None:
        """Halt, or add another reason to a halt already in place."""
        reasons = []
        if self._path.exists():
            try:
                reasons = list(json.loads(self._path.read_text(encoding="utf-8"))["reasons"])
            except (OSError, ValueError, KeyError, TypeError):
                reasons = [{"kind": "unreadable", "reason": "the earlier halt can't be read"}]
        if any(r.get("kind") == kind and r.get("reason") == reason for r in reasons):
            return
        entry = {"kind": kind, "reason": reason, "by": by, "at": at.isoformat()}
        reasons.append(entry)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Written whole and swapped in, so a crash can't leave a half-written file.
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps({"reasons": reasons}, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self._path)
        self._log("halted", entry)

    def resume(self, *, at: datetime, env: Mapping[str, str] = os.environ) -> str | None:
        """Clear the halt. Returns what was cleared, or None if nothing was halted."""
        require_owner("resume", env)
        why = self.active()
        if why is None:
            return None
        self._log("resumed", {"reason": why, "by": "owner", "at": at.isoformat()})
        self._path.unlink()
        return why

    def _log(self, what: str, entry: dict) -> None:
        self._history.parent.mkdir(parents=True, exist_ok=True)
        with self._history.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"event": what, **entry}) + "\n")
