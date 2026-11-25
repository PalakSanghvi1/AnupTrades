"""Stop keys from being committed. Prints where a secret is, never what it is.

  python scripts/check_secrets.py            check staged files (used by the git hook)
  python scripts/check_secrets.py --pending  check staged, changed and new files

Uses only the standard library, so it works before anything is installed.
"""

import fnmatch
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

BAD_NAMES = (".env", ".env.*", "*.pem", "*.key", "token*.json", "schwab_token*", "temp*.txt")
GOOD_NAMES = (".env.example",)

PATTERNS = {
    "Alpaca key": re.compile(r"\b(?:PK|AK|CK)[A-Z0-9]{16,}\b"),
    "Slack webhook": re.compile(r"hooks\.slack\.com/(?:services|workflows)/[A-Za-z0-9]+/\S+"),
    "Slack token": re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}"),
    "Discord webhook": re.compile(r"discord(?:app)?\.com/api/webhooks/\d+/\S+"),
    "GitHub token": re.compile(r"\b(?:gh[opsu]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "key or password": re.compile(
        r"(?i)(?:secret|api_?key|key_?id|token|passw(?:or)?d|webhook)\w*[\"']?\s*[:=]\s*"
        r"[\"']?(?=[^\s\"']*\d)[A-Za-z0-9/+_=-]{20,}"
    ),
}


def bad_name(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    if any(fnmatch.fnmatch(name, p) for p in GOOD_NAMES):
        return False
    return any(fnmatch.fnmatch(name, p) for p in BAD_NAMES)


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return (line number, kind) for each thing that looks like a secret."""
    return [
        (n, kind)
        for n, line in enumerate(text.splitlines(), 1)
        for kind, pattern in PATTERNS.items()
        if pattern.search(line)
    ]


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout


def _names(root: Path, *args: str) -> list[str]:
    return [n for n in _git(root, *args, "-z").decode("utf-8", "replace").split("\0") if n]


def find_secrets(root: Path, *, pending: bool = False) -> list[str]:
    """Describe every problem in what is, or could be, committed."""
    contents: list[tuple[str, bytes]] = [
        (name, _git(root, "show", f":{name}"))
        for name in _names(root, "diff", "--cached", "--name-only", "--diff-filter=ACMRT")
    ]
    if pending:
        changed = _names(root, "diff", "--name-only", "--diff-filter=ACMRT")
        new = _names(root, "ls-files", "--others", "--exclude-standard")
        for name in [*changed, *new]:
            path = root / name
            if path.is_file():
                contents.append((name, path.read_bytes()))
    problems = []
    for name, data in contents:
        if bad_name(name):
            problems.append(f"{name}: this kind of file must never be committed")
        problems += [
            f"{name}:{line}: looks like a {kind}"
            for line, kind in scan_text(data.decode("utf-8", "replace"))
        ]
    return sorted(set(problems))


def main() -> int:
    root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    problems = find_secrets(root, pending="--pending" in sys.argv[1:])
    if problems:
        print("COMMIT BLOCKED: this looks like it contains a secret.", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
