"""Claude Code PreToolUse hook: enforce the hard rules in CLAUDE.md.

This discourages mistakes. It is not a sandbox: a determined program could get around it.
That's acceptable with paper money only (BUILD_PLAN.md section 4).

Reads the tool call as JSON on stdin. Exit 0 allows it (or asks the owner, through JSON on
stdout); exit 2 blocks it. Anything unexpected blocks it.

Who is asking:
  - trader: a trading run. Any cloud session, unless TRADER_ROLE=builder is set for it.
  - builder: everything else, unless TRADER_ROLE=trader is set.
"""

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

SHELLS = {"Bash", "PowerShell", "Monitor"}
EDITORS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

# The owner's files. A builder may change them only when the owner says yes.
OWNER_FILES = ("config/charter.md", "config/risk_limits.yaml")
# A trading run changes research and records, never the rules or the code.
TRADER_LOCKED = (
    "config", "src", "tests", "scripts", ".claude", ".githooks",
    "claude.md", "build_plan.md", "pyproject.toml", "uv.lock", ".python-version",
    ".gitignore", ".gitattributes",
)  # fmt: skip

BROKER_HOST = re.compile(
    r"(?i)(?<![\w-])(?:(?:paper-|broker-)?api(?:\.sandbox)?\.alpaca\.markets|api\.schwabapi\.com)"
)
ORDER_CALL = re.compile(
    r"(?i)\b(?:submit_order|replace_order\w*|cancel_order\w*|close_position|close_all_positions|"
    r"exercise_options_position|place_order|(?:Market|Limit|Stop|StopLimit)OrderRequest)\b"
)
RUNS_CODE = re.compile(
    r"(?i)(?:^|[\s;&|(\\/])(?:python[\d.]*|py|ipython|node|deno|ruby)(?:\.exe)?\s"
)
DOT_ENV = re.compile(r"(?i)(?<![\w.])\.env(?!\.example\b)(?:\.\w+)?(?![\w-])")
GIT_COMMIT = re.compile(r"(?i)\bgit\b[^;&|\n]*\bcommit\b")
SKIP_HOOKS = re.compile(
    r"(?i)\bgit\b[^;&|\n]*(?:--no-verify|core\.hookspath)|\bgit\b[^;&|\n]*\bcommit\b[^;&|\n]*\s-n\b"
)
HOOK_SETUP = re.compile(r"(?i)^\s*git config(?: --local)? core\.hookspath \.githooks\s*$")
# The `trader` command however it's started (the script, the .exe or the module), then the
# subcommand, quoted or not, perhaps after `--`.
TRADER = r"""\btrader(?:\.exe|\.cli|[\\/]+cli(?:\.py)?)?["']?(?:\s+--)?\s+["']?"""
# Only the owner clears a halt.
RESUME = re.compile(rf"(?i){TRADER}resume\b")
# Only the owner closes stock left by an assignment.
CLOSE_STOCK = re.compile(rf"(?i){TRADER}close-stock\b")
# The records are written by the `trader` command only. Proposals are the agent's to write.
RECORDS = re.compile(r"(?i)(?<![\w.-])state[\\/]+(?!proposals\b)[\w*.]")
WRITES = re.compile(
    r"(?i)>|\b(?:tee|rm|mv|cp|del|touch|truncate|dd|patch|install|ln|sponge|"
    r"set-content|add-content|out-file|clear-content|remove-item|move-item|copy-item|"
    r"rename-item|new-item)\b|\bsed\b[^|;&]*\s-\w*i|\bperl\b[^|;&]*\s-\w*i|"
    r"\bgit\b[^;&|\n]*\b(?:checkout|restore|apply|reset|rm|mv|stash)\b"
)


class Block(Exception):
    """This call isn't allowed."""


class Ask(Exception):
    """The owner has to say yes first."""


def role(env: dict[str, str]) -> str:
    chosen = env.get("TRADER_ROLE", "").strip().lower()
    if chosen in {"trader", "builder"}:
        return chosen
    return "trader" if env.get("CLAUDE_CODE_REMOTE", "").lower() == "true" else "builder"


def relative(file_path: str, cwd: str) -> str | None:
    """The path inside the repo in lower case with forward slashes, or None if outside."""
    path = Path(file_path)
    if not path.is_absolute():
        path = Path(cwd or ROOT) / path
    resolved = os.path.normcase(os.path.realpath(path))
    root = os.path.normcase(os.path.realpath(ROOT))
    if resolved != root and not resolved.startswith(root + os.sep):
        return None
    return os.path.relpath(resolved, root).replace("\\", "/").lower()


def is_under(rel: str, folders: tuple[str, ...]) -> bool:
    return any(rel == f or rel.startswith(f + "/") for f in folders)


def check_edit(file_path: str, cwd: str, who: str) -> None:
    rel = relative(file_path, cwd)
    if rel is None:
        return
    if DOT_ENV.fullmatch(rel.rsplit("/", 1)[-1]):
        raise Block("keys go into .env by hand, by the owner")
    if who == "trader" and is_under(rel, TRADER_LOCKED):
        raise Block(f"a trading run can't change {rel}; suggest the change in the report")
    if is_under(rel, ("state",)) and not is_under(rel, ("state/proposals",)):
        if who == "trader":
            raise Block("the records in state/ are written by the `trader` command only")
        raise Ask(f"{rel} is a trading record. Did the owner ask to change it?")
    if rel in OWNER_FILES:
        raise Ask(f"{rel} belongs to the owner. Did the owner ask for this change?")


def mentions(command: str, rel: str) -> bool:
    """Whether a command names this path (either slash), as a whole path."""
    pattern = re.escape(rel).replace("/", r"[\\/]+")
    return re.search(rf"(?i)(?<![\w.-]){pattern}(?![\w-])", command) is not None


def check_shell(command: str, who: str) -> None:
    if BROKER_HOST.search(command):
        raise Block("orders and account data go through the `trader` CLI only")
    if RUNS_CODE.search(command) and ORDER_CALL.search(command):
        raise Block("orders go through the `trader` CLI only")
    if RESUME.search(command):
        raise Block("only the owner can resume trading, from their own terminal")
    if CLOSE_STOCK.search(command):
        raise Block("only the owner can close stock, from their own terminal")
    if DOT_ENV.search(command):
        raise Block("shell commands can't touch .env, so a key is never printed")
    if SKIP_HOOKS.search(command) and not HOOK_SETUP.match(command):
        raise Block("the commit checks can't be skipped")
    if GIT_COMMIT.search(command):
        from check_secrets import find_secrets

        problems = find_secrets(ROOT, pending=True)
        if problems:
            raise Block("possible secret in the files to commit:\n  " + "\n  ".join(problems))
    if WRITES.search(command) or RUNS_CODE.search(command):
        locked = [f for f in TRADER_LOCKED if mentions(command, f)]
        if who == "trader" and locked and WRITES.search(command):
            raise Block(f"a trading run can't change {', '.join(locked)}")
        if RECORDS.search(command):
            if who == "trader":
                raise Block("the records in state/ are written by the `trader` command only")
            raise Ask("this may change the trading records in state/. Did the owner ask for it?")
        owned = [f for f in OWNER_FILES if mentions(command, f)]
        if owned:
            raise Ask(f"this may change {', '.join(owned)}. Did the owner ask for it?")


def check(call: dict, env: dict[str, str]) -> None:
    tool, args = call["tool_name"], call["tool_input"]
    who = role(env)
    if tool in SHELLS:
        check_shell(args["command"], who)
    elif tool in EDITORS:
        check_edit(args.get("file_path") or args["notebook_path"], call.get("cwd", ""), who)


def main() -> int:
    try:
        check(json.load(sys.stdin), dict(os.environ))
    except Block as e:
        print(f"Blocked: {e}", file=sys.stderr)
        return 2
    except Ask as e:
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": str(e),
        }
        print(json.dumps({"hookSpecificOutput": decision}))
        return 0
    except Exception as e:  # fail closed, without echoing the command
        print(f"Blocked: the guard hook failed ({type(e).__name__})", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
