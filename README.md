# Options Trading Agent

An agent that researches US stocks, proposes options trades, and places them through a layer
of plain code that enforces your limits. **Paper money only for now.** Nothing here can place
a live trade.

- What's being built, and in what order: [BUILD_PLAN.md](BUILD_PLAN.md)
- The standing rules for Claude: [CLAUDE.md](CLAUDE.md)

## Set up on your PC

1. Install `uv`, the Python tool this project uses, then reopen your terminal:

   ```powershell
   winget install --id astral-sh.uv -e
   ```

2. In the project folder, install everything. `uv` fetches Python 3.12 for this project only:

   ```powershell
   uv sync
   ```

3. Turn on the check that stops keys from being committed:

   ```powershell
   git config core.hooksPath .githooks
   ```

4. Check that it all works:

   ```powershell
   uv run pytest
   ```

   ```powershell
   uv run trader check-config
   ```

5. When a phase needs your keys, copy `.env.example` to `.env` and paste them into `.env`
   yourself. Claude is blocked from reading that file.

   ```powershell
   Copy-Item .env.example .env
   ```

## Commands

| Command | What it does |
|---|---|
| `uv run trader --help` | Lists the commands |
| `uv run trader check-config` | Checks every file in `config/` and shows the active limits |
| `uv run trader status` | Market open or closed, your paper account, open positions |
| `uv run trader quote SPY AMZN` | Stock prices, with a warning if they can't be trusted |
| `uv run trader chain SPY` | Options for one stock, and which pass your limits |
| `uv run trader chain NFLX --expiry 2027-01-15` | One expiry date, for pricing a trade that is already open |
| `uv run trader screen` | Which stocks on your list pass your rules today (takes about a minute) |
| `uv run trader screen --sector energy` | The same for one sector |
| `uv run trader news AMZN` | Recent headlines |
| `uv run trader company NVDA` | Company figures, its last four earnings reports, analyst ratings |
| `uv run trader proposals` | Proposals in progress (`--all` for finished ones too) |
| `uv run trader propose ID` | Checks a proposal against every rule. Sends nothing |
| `uv run trader approve ID` / `decline ID` | Your decision, when approval is switched on |
| `uv run trader execute` | Sends every proposal that's ready, to the paper account |
| `uv run trader reconcile` | Compares our records with Alpaca's. Any difference halts trading |
| `uv run trader halt REASON` | **Stops everything** and cancels waiting orders. Open positions stay |
| `uv run trader resume` | Clears a halt. Only works from your own terminal, not for Claude |
| `uv run trader close-stock AAPL` | Closes stock left by an assignment (all of it, or `--qty 50`). Your terminal only. Afterwards, resume when you're satisfied |
| `uv run pytest` | Runs the tests |
| `uv run ruff check .` | Checks the code style |

## Your files

| File | What it holds | Who changes it |
|---|---|---|
| `config/charter.md` | Your goals and preferences | You |
| `config/risk_limits.yaml` | Your hard limits | You |
| `config/settings.yaml` | Mode, broker, approvals, notifications | You, for mode, broker and approval |
| `config/universe.yaml` | The list of stocks the agent may trade | You, or Claude when you ask |

After changing one, run `uv run trader check-config`. If anything is missing, misspelled or
too loose, it says what's wrong and nothing runs.

**Making a limit stricter:** change the number in `config/risk_limits.yaml`.

**Making a limit looser:** it's also capped in `src/trader/risk/ceilings.py`, on purpose, so a
typo can't remove a limit. Ask Claude in a build session to change both.

## Safety guards

- The git hook in step 3 blocks commits that contain anything that looks like a key.
- A Claude Code hook (`.claude/hooks/guard.py`) blocks direct broker calls, reading `.env`, and
  skipping the commit check. It asks you before Claude changes the charter or the risk limits.
- Claude can't clear a halt, and can't edit the trading records in `state/` directly.
- Cloud sessions count as trading runs. They can write research and journals, but not the
  rules or the code. For a cloud build session, set `TRADER_ROLE=builder` in its environment.

These prevent mistakes. They are not a sandbox, which is why live trading has to wait for
Phase 9.
