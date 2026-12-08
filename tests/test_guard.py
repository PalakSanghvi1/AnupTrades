"""The guard hook and the secret scanner.

Fake keys are put together at run time, so this file never looks like it holds one.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

from trader.config import PROJECT_ROOT

GUARD = PROJECT_ROOT / ".claude" / "hooks" / "guard.py"
BUILDER, TRADER = {}, {"CLAUDE_CODE_REMOTE": "true"}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load("guard", GUARD)
secrets = _load("check_secrets", PROJECT_ROOT / "scripts" / "check_secrets.py")

FAKE_ALPACA = "PK" + "A1B2C3D4E5F6G7H8I9"
FAKE_SLACK = "https://hooks.slack" + ".com/services/T000/B000/abcdef"


def decide(tool, env=BUILDER, **args):
    call = {"tool_name": tool, "tool_input": args, "cwd": str(PROJECT_ROOT)}
    try:
        guard.check(call, env)
    except guard.Block:
        return "block"
    except guard.Ask:
        return "ask"
    return "allow"


# --- who is asking ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "builder"),
        ({"CLAUDE_CODE_REMOTE": "true"}, "trader"),
        ({"TRADER_ROLE": "trader"}, "trader"),
        ({"CLAUDE_CODE_REMOTE": "true", "TRADER_ROLE": "builder"}, "builder"),
        ({"CLAUDE_CODE_REMOTE": "true", "TRADER_ROLE": "nonsense"}, "trader"),
    ],
)
def test_role(env, expected):
    assert guard.role(env) == expected


# --- shell commands ---------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["Bash", "PowerShell", "Monitor"])
@pytest.mark.parametrize(
    "command",
    [
        "curl -X POST https://paper-api.alpaca.markets/v2/orders",
        "Invoke-RestMethod https://API.ALPACA.MARKETS/v2/orders",
        "curl https://broker-api.sandbox.alpaca.markets/x",
        "curl https://api.schwabapi.com/trader/v1/accounts",
        'python -c "client.submit_order(x)"',
        "uv run python - <<'EOF'\nfrom x import LimitOrderRequest\nEOF",
        "cat .env",
        "Get-Content .\\.env",
        "grep KEY ./.env.local",
        "git commit --no-verify -m x",
        "git commit -n -m x",
        "git -c core.hooksPath=/dev/null commit -m x",
        "git config core.hooksPath /dev/null",
    ],
)
def test_blocked_for_everyone(tool, command):
    assert decide(tool, BUILDER, command=command) == "block"
    assert decide(tool, TRADER, command=command) == "block"


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest",
        "uv run trader check-config",
        "git status",
        "git push",
        "cat .env.example",
        "cat config/risk_limits.yaml",
        "grep -rn submit_order src",
        "curl https://data.alpaca.markets/v2/stocks",
        "git config core.hooksPath .githooks",
        "echo hello > journal/daily/2026-11-25.md",
        "python environment.py",
    ],
)
def test_allowed_for_everyone(command):
    assert decide("Bash", BUILDER, command=command) == "allow"
    assert decide("Bash", TRADER, command=command) == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "echo x > config/settings.yaml",
        "sed -i s/2/9/ src/trader/risk/ceilings.py",
        "rm -rf .claude/hooks",
        "cp x src\\trader\\risk\\rules.py",
        "Set-Content config\\universe.yaml x",
        "git checkout HEAD~1 -- src/trader/risk",
    ],
)
def test_a_trading_run_cannot_rewrite_the_rules_from_the_shell(command):
    assert decide("Bash", TRADER, command=command) == "block"
    assert decide("Bash", BUILDER, command=command) == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "sed -i s/2/9/ config/risk_limits.yaml",
        "echo x >> config\\charter.md",
        "python fix.py config/risk_limits.yaml",
    ],
)
def test_changing_owner_files_from_the_shell_asks_the_owner(command):
    assert decide("Bash", BUILDER, command=command) == "ask"


def test_committing_a_secret_is_blocked_before_git_runs(monkeypatch):
    import check_secrets  # guard.py puts scripts/ on the path

    found = []
    monkeypatch.setattr(check_secrets, "find_secrets", lambda root, pending: found)
    for command in ("git commit -m x", "git add -A && git commit -m x", "git -C . commit"):
        assert decide("Bash", BUILDER, command=command) == "allow"
    found.append("notes.md:2: looks like a Alpaca key")
    for command in ("git commit -m x", "git add -A && git commit -m x", "git -C . commit"):
        assert decide("Bash", BUILDER, command=command) == "block"


@pytest.mark.parametrize(
    "command",
    [
        "trader resume",
        "uv run trader resume --reset-high",
        "CLAUDECODE= uv run trader resume",
        "env -u CLAUDECODE .venv/Scripts/trader.exe resume",
        "& 'trader' resume",
        'uv run trader "resume"',
        "trader -- resume",
        "uv run python -m trader.cli resume",
        "python src\\trader\\cli.py resume --reset-high",
    ],
)
def test_no_agent_can_clear_a_halt(command):
    for tool in ("Bash", "PowerShell"):
        assert decide(tool, BUILDER, command=command) == "block"
        assert decide(tool, TRADER, command=command) == "block"


@pytest.mark.parametrize(
    "command",
    [
        "trader close-stock AAPL",
        "uv run trader close-stock AAPL --qty 50",
        "CLAUDECODE= uv run trader close-stock AAPL",
        "& 'trader' close-stock AAPL",
        ".venv/Scripts/trader.exe close-stock AAPL",
        'uv run trader "close-stock" AAPL',
        "trader -- close-stock AAPL",
        "uv run python -m trader.cli close-stock AAPL",
        "python src/trader/cli.py 'close-stock' AAPL",
    ],
)
def test_no_agent_can_close_stock(command):
    for tool in ("Bash", "PowerShell"):
        assert decide(tool, BUILDER, command=command) == "block"
        assert decide(tool, TRADER, command=command) == "block"


RECORD_WRITES = [
    "rm state/halt.json",
    "echo x >> state/orders.jsonl",
    "Remove-Item state\\halt.json",
    "cp x state/approvals/P-2026-11-30-001.json",
    "python fix.py state/fills.jsonl",
    "sed -i s/a/b/ state/equity.jsonl",
    "rm -rf state/*",
]


@pytest.mark.parametrize("command", RECORD_WRITES)
def test_the_records_cannot_be_rewritten_from_the_shell(command):
    assert decide("Bash", TRADER, command=command) == "block"
    assert decide("Bash", BUILDER, command=command) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "cat state/orders.jsonl",
        "git add state journal kb",
        "uv run trader execute",
        "uv run trader halt something looks wrong",
        "cp draft.json state/proposals/P-2026-11-30-001.json",
        "uv run trader propose state/proposals/P-2026-11-30-001.json",
    ],
)
def test_ordinary_use_of_the_records_is_fine(command):
    assert decide("Bash", TRADER, command=command) == "allow"


@pytest.mark.parametrize(
    "name", ["state/halt.json", "state/orders.jsonl", "state/approvals/P-2026-11-30-001.json"]
)
def test_the_records_cannot_be_edited(name):
    assert decide("Write", TRADER, file_path=str(PROJECT_ROOT / name)) == "block"
    assert decide("Write", BUILDER, file_path=str(PROJECT_ROOT / name)) == "ask"


# --- file edits -------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["Edit", "Write"])
@pytest.mark.parametrize("name", ["config/charter.md", "config/risk_limits.yaml"])
def test_owner_files(tool, name):
    for path in (name, str(PROJECT_ROOT / name), str(PROJECT_ROOT / "src" / ".." / name)):
        assert decide(tool, BUILDER, file_path=path) == "ask"
        assert decide(tool, TRADER, file_path=path) == "block"


@pytest.mark.skipif(os.name != "nt", reason="Windows ignores case in file names")
def test_owner_files_in_another_case():
    assert decide("Edit", BUILDER, file_path=str(PROJECT_ROOT / "CONFIG/Charter.MD")) == "ask"


@pytest.mark.parametrize(
    "name",
    [
        "src/trader/risk/ceilings.py",
        "src/trader/execution/executor.py",
        "src/trader/cli.py",
        "config/settings.yaml",
        "config/universe.yaml",
        ".claude/settings.json",
        ".claude/hooks/guard.py",
        ".githooks/pre-commit",
        "tests/test_guard.py",
        "scripts/check_secrets.py",
        "CLAUDE.md",
        "pyproject.toml",
    ],
)
def test_code_and_rules_are_for_builders_only(name):
    assert decide("Edit", BUILDER, file_path=str(PROJECT_ROOT / name)) == "allow"
    assert decide("Edit", TRADER, file_path=str(PROJECT_ROOT / name)) == "block"


@pytest.mark.parametrize(
    "name", ["journal/daily/x.md", "kb/companies/AAPL.md", "state/proposals/P.json", "configs.md"]
)
def test_a_trading_run_can_write_its_records(name):
    assert decide("Write", TRADER, file_path=str(PROJECT_ROOT / name)) == "allow"


@pytest.mark.parametrize("name", [".env", ".env.local", "src/.env"])
def test_nobody_writes_dot_env(name):
    assert decide("Write", BUILDER, file_path=str(PROJECT_ROOT / name)) == "block"


def test_dot_env_example_and_files_elsewhere_are_fine(tmp_path):
    assert decide("Write", BUILDER, file_path=str(PROJECT_ROOT / ".env.example")) == "allow"
    assert decide("Write", TRADER, file_path=str(tmp_path / "config" / "charter.md")) == "allow"


def test_notebooks_are_covered():
    path = str(PROJECT_ROOT / "src" / "x.ipynb")
    assert decide("NotebookEdit", TRADER, notebook_path=path) == "block"


# --- as Claude Code runs it -------------------------------------------------------------


def run(payload, command=None):
    env = {k: v for k, v in os.environ.items() if k not in ("TRADER_ROLE", "CLAUDE_CODE_REMOTE")}
    return subprocess.run(
        command or [sys.executable, "-B", str(GUARD)],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
    )


def payload(tool, **args):
    return json.dumps({"tool_name": tool, "tool_input": args, "cwd": str(PROJECT_ROOT)})


def test_exit_codes():
    assert run(payload("Bash", command="ls")).returncode == 0
    blocked = run(payload("Bash", command="cat .env"))
    assert blocked.returncode == 2
    assert "Blocked" in blocked.stderr
    asked = run(payload("Edit", file_path="config/charter.md"))
    assert asked.returncode == 0
    assert json.loads(asked.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize("bad", ["", "not json", "{}", "[]", '{"tool_name": "Bash"}'])
def test_anything_unexpected_is_blocked(bad):
    assert run(bad).returncode == 2


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a shell")
def test_the_shell_wrapper():
    wrapper = ["sh", str(GUARD.with_name("guard.sh"))]
    assert run(payload("Bash", command="ls"), wrapper).returncode == 0
    assert run(payload("Bash", command="cat .env"), wrapper).returncode == 2


# --- secrets ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        FAKE_ALPACA,
        f"url = {FAKE_SLACK}",
        "SECRET" + "_KEY=" + "abc123" * 6,
        '"api' + 'Key": "' + "x9" * 15 + '"',
        "-----BEGIN RSA " + "PRIVATE KEY-----",
        "gho_" + "a1" * 18,
        "discord.com/api/" + "webhooks/123/abc",
    ],
)
def test_secrets_are_found(text):
    assert secrets.scan_text(f"first line\n{text}\n")[0][0] == 2


@pytest.mark.parametrize(
    "text",
    [
        "ALPACA_API_KEY_ID=",
        "SLACK_WEBHOOK_URL=your-webhook-url-goes-here",
        "the token lasts 30 minutes",
        "token_handling_is_described_in_the_plan = True",
        'hash = "sha256:' + "ab12" * 16 + '"',
    ],
)
def test_ordinary_text_is_not_a_secret(text):
    assert secrets.scan_text(text) == []


@pytest.mark.parametrize("name", [".env", "a/.env.local", "x.pem", "token_1.json", "temp.txt.txt"])
def test_secret_files_by_name(name):
    assert secrets.bad_name(name)


@pytest.mark.parametrize("name", [".env.example", "src/trader/environment.py", "README.md"])
def test_ordinary_files_by_name(name):
    assert not secrets.bad_name(name)


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=False
        )

    git("init", "-q")
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.com")
    git("config", "core.hooksPath", ".githooks")
    for rel in (".githooks/pre-commit", "scripts/check_secrets.py"):
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        shutil.copy(PROJECT_ROOT / rel, tmp_path / rel)
        (tmp_path / rel).chmod(0o755)
    return tmp_path, git


def test_git_refuses_to_commit_a_key(repo):
    path, git = repo
    (path / "notes.md").write_text(f"hello\n{FAKE_ALPACA}\n")
    git("add", "notes.md")
    result = git("commit", "-m", "x")
    assert result.returncode != 0
    assert "notes.md:2" in result.stderr
    assert FAKE_ALPACA not in result.stderr


def test_git_refuses_to_commit_dot_env(repo):
    path, git = repo
    (path / ".env").write_text("A=1\n")
    git("add", "-f", ".env")
    assert git("commit", "-m", "x").returncode != 0


def test_git_commits_ordinary_files(repo):
    path, git = repo
    (path / "notes.md").write_text("hello\n")
    git("add", "notes.md")
    result = git("commit", "-m", "x")
    assert result.returncode == 0, result.stderr


def test_pending_also_covers_files_not_staged_yet(repo):
    path, _ = repo
    (path / "notes.md").write_text(FAKE_SLACK)
    assert secrets.find_secrets(path) == []
    assert secrets.find_secrets(path, pending=True) == ["notes.md:1: looks like a Slack webhook"]


def test_the_repo_itself_is_clean():
    files = subprocess.run(
        ["git", "ls-files", "-z"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    for name in filter(None, files):
        assert not secrets.bad_name(name), name
        text = (PROJECT_ROOT / name).read_text(encoding="utf-8", errors="replace")
        assert secrets.scan_text(text) == [], name
