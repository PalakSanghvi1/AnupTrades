# Options Trading Agent: Build Plan

**Audience:** Claude Code, working locally in this repo with the owner.
**How to use it:** Read the whole file before writing code. `CLAUDE.md` holds the standing rules; this file holds what to build and in what order. Ask the owner the questions in section 13 before starting Phase 1. Ask again whenever a decision affects money or risk.

Plan written 2026-11-22. The external facts in section 12 were checked that day. Re-verify any you depend on before building against them.

---

## 1. What we're building

An agent that researches US stocks every trading day, proposes options trades, places them through a rule-enforcing execution layer, journals its reasoning, and improves a knowledge base from the results.

It trades paper money on Alpaca first. It moves to real money at Schwab only after passing the written gates in section 11.

Not in scope: intraday or high-frequency trading, multiple users, or any account other than the owner's own. Backtesting was out of scope until 2026-11-25, when the owner allowed it (Phase 4b).

## 2. Owner's decisions so far

| Topic | Decision |
|---|---|
| Paper broker | Alpaca paper account, sized to match the planned live account ($10,000) |
| Live broker | Schwab (Trader API, Individual). Deferred 2026-11-25: paper only for now. Planned as a cash account, which limits strategies (section 12) |
| Live rollout | Start with $500 to $1,000, then $10,000, then more as trust grows |
| Strategies | Agent chooses, within capped-loss strategies: long calls and puts, defined-risk spreads, cash-secured puts and covered calls (wheel). Stock may be held from assignment or as a deliberate repair when that limits losses. **For now: only long calls and long puts** (owner, 2026-12-01). Spreads and condors are paused until one supervised spread has gone through and an assignment has been rehearsed. The wheel and holding stock are off |
| Trade length | Hold 3 to 10 trading days, using options that expire 21 to 45 calendar days out at entry (2026-11-25). Three days is a target, not a minimum: a stop or take-profit may exit sooner. The proposal's `time_stop` is at most 10 trading days after entry |
| Profit goal | About $100 per day on $10k, **aspirational only**. Risk limits always win |
| Max drawdown | 10% from the account's high: halt and wait for the owner |
| Universe | A fixed list of 50 tech, health, pharma and energy companies in `config/universe.yaml` (2026-11-25). Nothing else is traded. Each still has to pass the liquidity filter. The earlier animals/food exclusion was dropped |
| Cadence | Undecided. Start with one run per trading day; design for adding more |
| Live autonomy | Owner approves each trade at first; switch to automatic within limits after a track record |
| Reports and approvals | Claude mobile app, email, and Slack/Discord all built, switchable in config. Slack is on from day one (2026-11-25) |
| Run location | Cloud scheduled tasks (2026-11-25). The CLI still has to run on the owner's Windows PC for building and manual runs |
| Data budget | Spend what's needed; list the costs |
| Owner's experience | New to options. Reports and knowledge base must explain terms in plain language |

## 3. Design principles

These apply to every phase. If a later instruction conflicts with one, stop and ask the owner.

1. **The agent proposes; code decides.** The LLM never sends an order to a broker directly. It writes a structured proposal. Deterministic code validates it against hard limits and submits it.
2. **Risk comes before the target.** The profit goal is a scoreboard. No trade is ever taken, sized up, or held longer in order to reach it. "No trade today" is a normal outcome.
3. **The owner owns the limits.** `config/charter.md` and `config/risk_limits.yaml` are changed only when the owner asks in conversation. The agent may suggest changes in its reports.
4. **Git is the memory.** Cloud runs start from a fresh clone, so anything not committed and pushed is lost. Knowledge, journals, and state all live in the repo.
5. **The broker is the source of truth.** Positions and cash come from the broker each run. The local ledger is reconciled against it, never the other way round.
6. **Be pessimistic about paper results.** Paper fills are simulated and flatter the strategy. Keep a second, pessimistic P&L alongside the broker's.
7. **Fail closed.** Stale quotes, an API error, a ledger mismatch, a missing config value, or a closed market all mean: take no trading action, write down what happened, notify the owner.
8. **Write for a beginner.** Every proposal states the maximum loss in dollars, the breakeven, and what has to happen for it to profit.
9. **Keep the core broker-agnostic.** Everything outside `brokers/` works against an interface, so swapping Alpaca for Schwab touches one adapter.

## 4. Architecture

```
            Run trigger (manual, cloud scheduled task, or desktop scheduled task)
                                        │
                                        ▼
┌──────────────────────────── Agent (Claude Code session) ────────────────────────────┐
│ 1. trader status        clock, mode, halts, account, open positions                  │
│ 2. Read kb/ and journal/                                                             │
│ 3. Manage open positions against their written exit plans                            │
│ 4. Screen, then research a few candidates (news, filings, estimates, chain)          │
│ 5. Write proposals (JSON) with thesis and exit plan                                  │
│ 6. Journal, update kb/, send report, commit and push                                 │
└───────────────────────────────────────┬──────────────────────────────────────────────┘
                                        │ proposals only
                                        ▼
┌──────────────────────── Execution layer (plain Python, no LLM) ──────────────────────┐
│ Schema check → risk engine → approval check → fresh-quote check → broker adapter     │
│ Logs every decision. Rejects with a reason. Enforces halts and the kill switch.      │
└───────────────────────────────────────┬──────────────────────────────────────────────┘
                                        ▼
                     Broker adapter: Alpaca (paper) │ Schwab (live)
```

The `trader` CLI is the only interface the agent uses for account data, quotes, proposals, and orders.

**Do not give the trading agent the Alpaca MCP server's order tools.** That server can place orders directly, which bypasses the risk engine. If it's used at all, restrict it to read-only toolsets.

**Known weakness, and the fix.** During the paper phase the executor runs inside the agent's session, so the agent could in principle call the broker API itself. Permission rules and hooks (Phase 1) discourage this but are not a sandbox. That is acceptable with paper money. Before any live trading, the executor must move out of the agent's session so live broker credentials never exist where the LLM runs (Phase 9).

## 5. Repo layout

```
.
├── CLAUDE.md                     standing rules for build sessions and trading runs
├── BUILD_PLAN.md                 this file; keep the phase checklist current
├── README.md                     setup and day-to-day commands, for the owner
├── pyproject.toml
├── .env.example                  names of required secrets; real .env is gitignored
├── .claude/
│   ├── settings.json             permission rules and hooks (section 6.4)
│   └── skills/
│       ├── daily-run/            the trading-day procedure (section 8)
│       ├── evaluate-candidate/   how to research one company and its options
│       ├── manage-position/      checking an open trade against its exit plan
│       ├── post-trade-review/    grading a closed trade
│       └── weekly-review/        scorecard, lessons, knowledge-base cleanup
├── config/
│   ├── charter.md                owner's goals and preferences   (owner-edited only)
│   ├── risk_limits.yaml          hard limits, by profile          (owner-edited only)
│   ├── settings.yaml             mode, broker, approvals, notifications, run size
│   └── universe.yaml             liquidity filter, allow list, deny list
├── src/trader/
│   ├── cli.py                    single entry point
│   ├── config.py                 loads and validates config/
│   ├── models.py                 Proposal, Order, Fill, Position, AccountSnapshot
│   ├── brokers/                  base.py (interface), alpaca.py, schwab.py
│   ├── credentials.py            loads keys; refuses anything but paper keys
│   ├── data/                     screening, company facts (provider not chosen yet)
│   ├── risk/                     ceilings.py, rules.py (one function per rule), engine.py
│   ├── execution/                executor.py, approvals.py, halts.py
│   ├── ledger/                   store.py, reconcile.py, metrics.py
│   ├── notify/                   base.py, claude_session.py, email.py, slack.py, discord.py
│   └── reports/                  daily.py, scorecard.py
├── kb/
│   ├── README.md                 index and writing conventions
│   ├── trading/                  glossary.md, strategies/, lessons.md, hypotheses.md
│   ├── companies/                one file per ticker
│   ├── market/                   notes on the current market backdrop
│   └── watchlist.md
├── journal/
│   ├── daily/YYYY-MM-DD.md
│   ├── trades/<trade-id>.md      thesis at entry, updates, review at exit
│   └── reviews/YYYY-Www.md
├── state/                        proposals/, approvals/, orders.jsonl, fills.jsonl,
│                                 equity.jsonl, events.jsonl, halt.json, halts.jsonl
├── scripts/                      schwab_auth.py, run wrappers
└── tests/
```

Stack: Python 3.12, `uv`, `alpaca-py`, `pydantic`, `pytest`, `ruff`. State is JSON and JSONL files in the repo so it survives fresh clones and shows up in diffs. Only one run may write state at a time; use a lock file and refuse to start if one is held.

## 6. Configuration

### 6.1 `config/charter.md` (owner-edited)

Create it with this starting content and have the owner review it:

```markdown
# Charter

## Purpose
Grow the account by trading options on liquid US stocks, while protecting capital first.

## Goals
- Aspirational: average about $100 per trading day on a $10,000 account.
  This is a scoreboard, not a quota. Never take or enlarge a trade to reach it.
- Hard: never lose more than 10% from the account's high without stopping for my review.

## Preferences
- Short swing trades, roughly 3 to 10 trading days. (Exact meaning: see settings.)
- Strategies with a known maximum loss.
- Holding stock is acceptable after assignment, or as a deliberate step to limit a loss,
  with a written reason. It is not a way to avoid admitting a trade failed.
- Large, liquid names first. Others only if they pass the liquidity filter.

## How I want to be told things
- I'm new to options. Explain terms the first time they appear in a report.
- For every trade: what I can lose in dollars, the breakeven, what has to happen to win.
- Tell me when you did nothing and why.
```

### 6.2 `config/risk_limits.yaml` (owner-edited)

These are starting values for the owner to edit, not recommendations. The risk engine reads the active profile and rejects anything outside it. Put absolute ceilings in code as constants so a bad config value can't remove a limit.

```yaml
profiles:
  paper_10k:                       # also used for the $10k live stage
    account:
      max_drawdown_halt_pct: 10    # from equity high-water mark; halts until owner resets
      daily_loss_halt_pct: 3       # no new entries for the rest of the day
      weekly_loss_halt_pct: 6      # no new entries for the rest of the week
    per_trade:
      max_loss_pct: 4              # max defined loss per trade ($400 on $10k)
    portfolio:
      max_open_positions: 5
      max_total_risk_pct: 20       # sum of max losses across open option positions
      max_per_ticker_exposure_pct: 30   # premium at risk + collateral + stock value
      max_new_entries_per_day: 3
    strategies_allowed:
      - long_call
      - long_put
      # Paused 2026-12-01 until one supervised spread goes through:
      # debit_spread, credit_spread, iron_condor.
      # Off for now, owner's decision 2026-11-25: cash_secured_put, covered_call,
      # stock_from_assignment, stock_repair. Their worst case (stock goes to zero) can't
      # fit max_loss_pct. Before turning any back on, the owner decides how to size them.
    strategies_forbidden:
      - naked_call
      - uncovered_put
      - short_stock
      - any_position_with_undefined_max_loss
      - borrowing_on_margin
    orders:
      option_order_types: [limit]  # no market orders on options
      max_quote_age_seconds: 60
    liquidity:
      min_open_interest: 500
      min_option_volume: 100
      max_spread_pct_of_mid: 10
      min_underlying_avg_volume: 1000000
    timing:
      same_day_round_trips: true        # closing the day a trade opened is allowed (owner, 2026-11-25)
      hold_through_earnings: false      # unless the proposal is tagged as an earnings trade
      close_before_expiry_days: 1       # never carry any option into expiration unattended:
                                        # long or short, including the short legs of spreads
      entry_dte_range: [21, 45]         # calendar days to expiry at entry; owner confirmed 2026-11-25

  live_tiny:                       # $500 to $1,000; purpose is testing execution, not returns
    account:
      max_drawdown_halt_usd: 150
      daily_loss_halt_usd: 75
    per_trade:
      max_loss_usd: 100
    portfolio:
      max_open_positions: 2
      max_new_entries_per_day: 1
    strategies_allowed: [long_call, long_put, debit_spread]
    # other sections inherit from paper_10k
```

Notes for the build:

- Percent limits don't work on a $500 account (4% is $20), which is why `live_tiny` uses dollar caps. Most strategies are not possible at that size. That stage exists to prove the Schwab plumbing.
- With a 30% per-ticker cap on $10k, a cash-secured put is only possible on strikes up to about $30. The wheel will be limited to cheaper stocks until the account is larger. Say so in reports instead of loosening the cap.
- Max loss for a proposal is computed by the risk engine from the legs, never taken from the agent's own number.
- Holding stock is off, but early assignment on a spread's short leg can still hand the account shares. Phase 3 must define how that position gets closed. Entry limits must not block that close, but the quote-freshness check still applies (section 7.1).

### 6.3 `config/settings.yaml`

```yaml
mode: paper                 # paper | shadow | live     (owner changes this, nobody else)
broker: alpaca              # alpaca | schwab
risk_profile: paper_10k

approval:
  required: false           # paper: false.  live: true until the owner changes it
  mode: session             # session | github_pr      (section 10)
  proposal_ttl_minutes: 60  # unapproved proposals expire

notify:
  channels: [slack]               # any of: claude_session, email, slack, discord
  on: [daily_report, proposal_needs_approval, order_filled, halt, error]

run:
  timezone: America/New_York
  max_deep_dives_per_run: 6       # keeps each run inside usage limits
  profile: daily_single           # daily_single | open_mid_close   (section 8)
```

`shadow` mode means: do everything, including building the order, but don't submit it. It's used when first pointing at Schwab.

### 6.4 `.claude/settings.json`

- Deny edits to `config/charter.md`, `config/risk_limits.yaml`, `src/trader/risk/**`, and `src/trader/execution/**` during trading runs. Build sessions may edit the code paths, never the two owner files without being asked.
- Deny shell commands that hit broker order endpoints directly (`curl` to broker hosts, ad hoc Python using the SDK's order calls).
- Add a hook that blocks a commit if `.env` or anything matching a key pattern is staged.
- Check current Claude Code docs for the permission-rule and hook syntax before writing this file.

## 7. Data contracts

### 7.1 Proposal

The agent writes one JSON file per proposal to `state/proposals/`. Validate with pydantic; reject unknown fields.

```json
{
  "id": "P-2026-11-23-001",
  "created_at": "2026-11-23T09:41:00-05:00",
  "action": "open",
  "strategy": "debit_spread",
  "underlying": "XYZ",
  "legs": [
    {"side": "buy",  "type": "call", "strike": 50, "expiry": "2026-12-18", "qty": 1},
    {"side": "sell", "type": "call", "strike": 55, "expiry": "2026-12-18", "qty": 1}
  ],
  "limit_price": 1.85,
  "thesis": "Plain-language reason for the trade.",
  "expected": {"direction": "up", "move_pct": 4, "by": "2026-12-04"},
  "invalidation": "What would prove the thesis wrong.",
  "exit_plan": {"take_profit": "...", "stop": "...", "time_stop": "2026-12-04"},
  "confidence": "low | medium | high",
  "sources": ["kb/companies/XYZ.md", "https://..."],
  "plain_summary": {"max_loss_usd": 185, "max_gain_usd": 315, "breakeven": 51.85,
                    "needs": "XYZ above 51.85 by Dec 18"}
}
```

`action` is one of `open`, `close`, `roll`, `adjust`. All but `open` also need `closes`, the id of the trade they act on. Closing and rolling go through the same pipeline; a close that reduces risk skips the entry limits but never the quote-freshness check.

### 7.2 Lifecycle

`proposed → rejected (with reason)` or `validated → awaiting_approval → approved | expired | declined → submitted → filled | partially_filled | cancelled`

Every transition is appended to `state/orders.jsonl` with a timestamp and the rule or person responsible.

### 7.3 Ledger

- `fills.jsonl`: each fill as the broker reported it, plus `pessimistic_price` (the ask for buys, the bid for sells, at submission time).
- `equity.jsonl`: one account snapshot per run: equity, cash, high-water mark, drawdown.
- `trader reconcile` compares ledger positions with broker positions. Any difference sets a halt.

## 8. The agent's run

The `daily-run` skill is the procedure. Each run type starts the same way, and what it's allowed to do depends on the clock, not on when it was scheduled. Scheduled runs can start late, and desktop catch-up runs can fire hours after their slot.

1. `trader status`. Reports market open or closed, mode, active halts, account snapshot, open positions, and pending proposals. If the market is closed or a halt is active, the run is research-only.
2. `trader reconcile`. Stop on any mismatch.
3. Read `config/charter.md`, `kb/README.md`, `kb/trading/lessons.md`, the last three daily journals, and the trade file for every open position.
4. **Manage open positions first** using the `manage-position` skill: compare each with its written exit plan and propose `close`, `roll`, or hold with a reason.
5. **Screen.** `trader screen` applies the liquidity filter and returns candidates. Add names from `kb/watchlist.md` and from today's earnings and news.
6. **Research** up to `max_deep_dives_per_run` candidates with the `evaluate-candidate` skill: recent news, filings, estimates and guidance, price action, implied volatility, the option chain. Use subagents for parallel per-company research. Update `kb/companies/<TICKER>.md` whether or not a trade results.
7. **Propose** zero or more trades. Run `trader propose <file>` for each; read the engine's verdict.
8. **Execute or wait.** If approval is not required, `trader execute` submits validated proposals. If it is, send the approval request and stop.
9. **Write up.** Daily journal, trade files, knowledge-base updates, then the report through `trader notify`.
10. Commit and push. A run that doesn't push has not finished.

Run profiles:

| Profile | Runs | Use |
|---|---|---|
| `daily_single` | One run about 30 to 60 minutes after the open | Starting point |
| `open_mid_close` | After the open, midday position check, before the close | If single runs prove too slow to manage exits |

Between runs, exits are protected by resting orders at the broker where the broker supports them. Check which option order types Alpaca and Schwab accept. If stop-type orders aren't available for options, build a small non-LLM monitor script (plain cron) that enforces the written stop for each open trade and can only reduce risk.

## 9. Knowledge base and learning loop

The loop is: thesis written at entry → outcome → review → lesson → changed behavior. The danger is learning from luck, so the rules below are deliberately slow.

- **Trade file** (`journal/trades/`): the proposal's thesis and exit plan at entry, dated updates, then a review at exit.
- **Post-trade review** grades two things separately: was the *process* sound (thesis, sizing, exit followed), and what was the *outcome*. A good process with a bad outcome is not a mistake. A bad process with a good outcome is.
- **`kb/trading/hypotheses.md`**: ideas with a count of supporting and contradicting trades.
- **`kb/trading/lessons.md`**: a hypothesis moves here only with at least five supporting trades and no strong contradicting evidence, or when the owner says so. Each lesson cites its trades.
- **Weekly review** (`weekly-review` skill): scorecard, thesis accuracy (direction, size, timing), lessons added or retired, stale company notes pruned, and a short "changes I'd suggest to the charter or limits" section for the owner.
- **Company notes** have a fixed shape: what the company does, what moves the stock, upcoming dates, option liquidity, history of our trades in it, open questions. Each fact carries a date and source.
- **Glossary** (`kb/trading/glossary.md`): every term used in a report is defined here in one or two plain sentences.

Scorecard metrics, always shown on both broker fills and pessimistic fills: number of closed trades, win rate, average win and loss, expectancy per trade, total P&L, max drawdown, progress against the aspirational target, and the same period's result for simply holding SPY.

## 10. Notifications and approvals

**Notifications** are one-way and pluggable. Every enabled channel gets the same rendered message. Switching channels means editing `notify.channels`, or running `trader notify --channels email,slack`.

| Channel | How | Needs |
|---|---|---|
| `claude_session` | The run's final message is the report. Local runs connected through Remote Control can push to the owner's phone; cloud runs show up as sessions in the Claude mobile app | Claude mobile app signed in |
| `email` | SMTP | Host, user, app password in `.env` |
| `slack` | Incoming webhook | Webhook URL in `.env` |
| `discord` | Webhook | Webhook URL in `.env` |

**Approvals** have one canonical record, `state/approvals/<proposal-id>.json`, and two modes:

- `session`: the owner replies in the Claude session (phone or desktop), for example "approve P-2026-11-23-001, decline 002", and the agent runs `trader approve` or `trader decline`. The owner can also run those commands in a terminal. Convenient, but the agent is the one recording the approval, so it relies on the audit log and on every execution being reported.
- `github_pr`: proposals arrive as a pull request; merging is the approval; the executor only reads the main branch. Slower, but the agent cannot approve its own trade.

Build both. Tell the owner plainly which one is active. Email, Slack, and Discord carry the request and a link; they don't accept approvals. Approve-by-button in Slack or Discord needs an always-on bot and is an optional later addition.

At execution time the executor re-checks the quote. If the price has moved beyond the proposal's limit or the proposal has expired, it does not chase; it marks the proposal expired and reports it.

## 11. Build phases

Tick these off in this file as they're completed. Don't start a phase until the previous one meets its acceptance criteria.

### Phase 0: Accounts (owner, can start today)

- [x] Private GitHub repo created; this file and `CLAUDE.md` committed. (2026-11-22: github.com/PalakSanghvi1/AnupTrades)
- [x] (2026-11-25: paper keys work; balance set to $10,000) Alpaca account opened; paper API keys generated. Set the paper account's starting balance to $10,000 if the dashboard offers that. If it doesn't, tell Claude Code, so the risk engine treats only $10,000 of the paper balance as usable equity.
- [ ] Schwab: options trading approval applied for, and a Trader API (Individual) app registered on the developer portal. Both involve review time, so start now even though they're not needed until Phase 9.
- [ ] Email, Slack, or Discord credentials gathered for whichever channels will be used.

### Phase 1: Foundations

- [x] Scaffold the repo layout, `pyproject.toml`, lint, tests, `.env.example`, `.gitignore`.
- [x] Config files from section 6, loaded and validated at startup.
- [x] `models.py` schemas.
- [x] `.claude/settings.json` guards from section 6.4.
- [x] `README.md` with setup steps the owner can follow.

*Done when:* `uv run pytest` passes, `trader --help` works, a bad config value fails loudly.

Done 2026-11-25. Carried forward:

- **Phase 3:** the executor must use `risk/ceilings.py`.
- **Phase 7:** check that the guard hook runs in cloud sessions. The docs say a cloud session inside a claude.ai project doesn't load the repo's hooks or permission rules, so the scheduled task must not be created in one. `core.hooksPath` is not set in a fresh clone.
- **Phase 9:** `live_tiny` inherits every limit it doesn't set, including the weekly 6% halt ($30 on $500) and the 20% total-risk cap ($100 on $500). The owner reviews this before going live.

### Phase 2: Read path

- [x] Broker interface in `brokers/base.py`; Alpaca adapter for account, positions, clock, quotes, option chains.
- [x] Data modules: news, earnings calendar, fundamentals and estimates. Compare providers on current price and coverage, recommend one to the owner, and list the monthly cost before subscribing to anything.
- [x] `trader status`, `trader quote`, `trader chain`, `trader screen` with the liquidity filter.

*Done when:* the owner can run each command against the paper account and read the output.

Status 2026-11-25: every command was run against the paper account during market hours. The owner chose Finnhub Free ($0) for earnings dates; news comes from Alpaca. **Still open in the data-modules item:** company fundamentals.

Status 2026-12-01: company figures come from Finnhub Free too ($0), through `trader company TICKER`: size, P/E, growth, margins, debt, the last four quarters' earnings against estimates, and analyst ratings. Checked with the real key: estimates beyond the next quarter (`eps-estimate`, `revenue-estimate`) need a paid plan, and the earnings calendar has no past dates, so it can't supply past earnings dates for the history tests. The next quarter's estimate comes with the earnings date. Finnhub's quarter dates are rough labels (NVIDIA's quarter that ended in October 2026 is labelled 2026-12-31), so reports use the company's fiscal quarter instead.

Finnhub Free, checked with a real key on 2026-11-25: 60 calls a minute; earnings calendar works at least 90 days ahead by company; price targets and ETF holdings are refused. A market-wide calendar request is capped at 1,500 rows, so use one company at a time. The screen ran on all 50 stocks in 76 seconds and 30 passed.

Carried forward:

- **Free stock quotes can be badly wrong.** They come from one exchange. TGT showed $162.49 / $181.19 while trading at $171.86. `trader quote` flags any gap over 0.5%. **Phase 3:** never use the middle of an untight stock quote.
- **Free option quotes are indicative**, so a fresh timestamp doesn't make them exact. Judge paper results with that in mind until the real-time feed in Phase 6.
- **Phase 3:** `hold_through_earnings` needs earnings dates. If the date is unknown, reject the entry.
- **The limit leaves few single options** (it was $200 when checked; now $400). On 2026-11-25, within 10% of the stock price: 30 liquid options at $2.00 or less for SPY, 3 for TGT, none for AMZN. Spreads can fit, but they don't count toward Gate A. Across 50 tech, health, pharma and energy names, usable single options existed for 5 at $200, 8 at $300 and $400, and 20 at $800; debit spreads for 9, 16, 21 and 23.
- **Earnings dates are estimates.** Two were on market holidays (NFLX on 2027-01-18 and OXY on 2027-02-15), and the before/after-market times look unreliable. Phase 3 keeps 5 days clear of the date, or 14 if it isn't a trading day, and ignores the time of day.
- **Earnings can land inside the window.** AVGO, ADBE, ORCL, CRM and MU report on 2026-12-02 to 2026-12-17, before the options that expire 21 to 45 days out. The rule is not to hold through them.

### Phase 3: Risk engine, executor, ledger

- [x] One function per rule in `risk/rules.py`, each with tests for pass, fail, and edge cases.
- [x] Max loss computed from legs for every allowed strategy; anything it can't classify is rejected.
- [x] `trader propose`, `trader execute`, `trader approve`, `trader decline`, `trader reconcile`, `trader halt`, `trader resume` (resume is owner-only).
- [x] Ledger with pessimistic fills; drawdown and loss halts.
- [x] Assignment, exercise, and expiration handling. Alpaca doesn't push assignment events over its websocket, so poll for them.

*Done when:* tests cover every limit in `risk_limits.yaml`; a hand-written proposal goes through to a paper fill and shows up in the ledger; a deliberately bad proposal for each rule is rejected with a clear reason; forcing a ledger mismatch triggers a halt.

Status 2026-11-25: built, with 1,009 tests. A deliberately bad proposal for every rule is rejected, and a forced mismatch halts (both in tests). A real NVDA option was checked live and failed only the market-closed and old-quote rules. **Still to do before this phase is done:** the owner sends the first paper order during market hours. (Closing stock after an assignment was built on 2026-12-08.)

Status 2026-12-17: the first paper order went through with the owner watching: a PFE $26 put, filled at $0.65 and matching Alpaca's records afterwards ([trade](journal/trades/P-2026-12-17-002.md)). That meets this phase's "done when" list; closing it is still to come. Found on the way:

- **Free option quotes understate the cost.** The screen showed $0.60; the order filled at $0.65. The ledger's pessimistic price was taken from the same quote, so it came out *better* than the real fill. Until the real-time feed (Phase 6), the pessimistic ledger isn't pessimistic.
- **A fill is dated when we first see it,** not when it happened, because nothing reads Alpaca's fill time yet.
- **A loose limit is caught.** The first attempt was set $0.15 above a price that then fell, and the rule against a limit far above the market stopped it.

How it behaves:

- **During a drawdown halt, closes that reduce risk can still go out** (owner, 2026-11-25); new trades wait until the owner resumes. Every other halt (the owner's own `trader halt`, a records mismatch, an unknown order, fill or event, an assignment, an order whose fate isn't known, or a halt file that can't be read) blocks everything. The daily and weekly loss stops block new trades only.
- **A trade can be closed the day it opened** (owner, 2026-11-25). Alpaca's pages say the pattern-day-trader rule and its $25,000 minimum were removed; our trades are fully covered by cash, so its new intraday margin rule shouldn't apply.
- **Rolls and adjustments aren't built.** Close the trade, then open a new one.
- **Assignment or exercise** is recorded from Alpaca's activity feed and halts trading. The owner closes any resulting stock with `trader close-stock TICKER` (built 2026-12-08), from their own terminal; Claude can't run it. It works during any halt, leaves the halt in place, and refuses if our records and Alpaca's disagree about that stock, if another order on it is waiting, or if the market is closed. It sends a day limit order 1% through the last trade (`--limit` may go up to 10%), regular hours only, written to `state/stock_orders.jsonl` before it's sent and never sent twice. Not yet tried with a real assignment.
- **Extra rules added:** the agent's stated maximum loss must match the real one within $1; a limit price can't be more than 10% away from the market on the costly side; new trades keep 5 days clear of an earnings estimate, or 14 if the date isn't a trading day.
- **Orders are written down before they're sent**, and carry the proposal id. An order whose fate isn't known halts trading and is never sent again.
- A proposal that closes a trade names it in a new field, `closes`.

Not yet confirmed with a real order: the fills Alpaca reports for each leg of a spread, and the sign of the quantity on assignment activity. Alpaca's order page says a positive multi-leg price is a debit and a negative one is a credit. **Update 2026-12-23:** a real paper spread confirmed that each leg's fill is reported with its own price, and that a negative price is a credit ([trade](journal/trades/P-2026-12-23-004.md)). The assignment sign is still unconfirmed.

### Phase 4: Knowledge base bootstrap

Research only, so this can run as parallel cloud sessions while Phase 3 is built locally.

- [x] `kb/trading/glossary.md` and a beginner's primer on how options work.
- [x] One playbook per allowed strategy in `kb/trading/strategies/`: what it is, when it fits, max loss and gain, how it goes wrong, how to exit.
- [x] `kb/README.md` conventions; empty `lessons.md` and `hypotheses.md` with their rules.
- [x] Initial watchlist with a company note for each name.

*Done when:* the owner has read the primer and playbooks and they make sense to someone new to options.

Status 2026-11-25: written, waiting for the owner to read the [guide](kb/trading/primer.md) and the five playbooks. The watchlist starts with 8 of the 50 stocks. Tests check that playbook numbers match the risk engine, links work, and every company fact has a date.

Found while writing it:

- **Dividends aren't checked by any rule.** A sold call can be assigned just before the ex-dividend date. Credit spreads, iron condors and call debit spreads are affected. A rule needs dividend dates, which we don't collect yet. **Fixed 2026-12-23:** Alpaca's free plan lists past and announced ex-dividend dates, and `dividend_clear` refuses a trade that sells a call if one falls before 5 days after the planned exit, is due but not announced, or can't be read. Alpaca looks dividends up by payment date, so the search reaches 120 days past the last day needed. Not covered: a stock's very first dividend, if Alpaca's record of it isn't complete yet (its Python library can't ask for incomplete ones).
- **The hurdle.** In a model with typical prices, a single call needs the stock up about 0.9% in 5 days to break even. The best published weekly edge found was about 0.3%.
- **History tests also need** past VIX values (H-002) and past earnings dates (H-005).

### Phase 4b: History tests (allowed by the owner 2026-11-25)

Comes after Phases 3 and 4, so it reuses the real risk rules and tests ideas that research wrote down first.

- [ ] A small, read-only backtester: daily steps, past stock and option prices from Alpaca, the same limits as the risk engine. It never touches the broker's order functions.
- [x] A test log that records every idea tried, including failures, before its result is known.
- [x] Every result shown next to a random control on the same stocks and days, and next to holding SPY.

Rules, so history doesn't fool us:

- **Write the idea down first** in `kb/trading/hypotheses.md`, with what would prove it wrong.
- **Split the data.** Explore on February 2024 to September 2025. Check once on October 2025 to June 2026. Keep July 2026 onward untouched for the last check.
- **Charge for costs.** Past bid and ask prices aren't available, so assume a price gap, and repeat the test at double that cost. An idea that only works at the lower cost fails.
- **Enter at the next day's price**, never at a price the rule needed to see first.
- **The agent's own judgment** can only be replayed on dates after the training cutoff of the model making the call, using only news and data from before each simulated day.
- **The 50-stock list was picked in November 2026**, so past results on it look too good. Only the difference from the random control counts.
- Passing a history test earns a paper trial. It never counts toward Gate A.

*Done when:* a deliberately useless rule shows no edge over the random control, a rule that peeks at the future is caught by a test, and one written-down idea has been run through all three periods.

Status 2026-11-25: the stock version is built and meets the "done when" list. The useless rule showed no edge (test 3), a peeking rule is caught by tests, and H-001 went through all three periods and failed. `trader backtest IDEA --period ...` runs an idea. **Still open in the first item:** the option version is built and tested on made-up prices, but hasn't been run on Alpaca's past option prices yet.

Status 2026-12-01: the weekly option study runs on Alpaca's past option prices with the owner's limits (single options, $400 a trade, 21 to 45 days to expiry, 3 new and 5 open, one per stock). Codex reviewed it twice; 8 of its 15 points were fixed. Explore-period results: H-008 failed, H-003 failed (a 6-point lead over random that luck explains 15% of the time), and the random baseline is in `hypotheses.md` (D-002). **Still open in the first item:** past earnings dates, so the study can leave out trades held through earnings as the risk engine does.

Learned while building it:

- One random scramble against 20 random runs is too twitchy a fairness check. The tester check now runs 30 scrambles against 100 random runs.
- A rule that keeps its own copy of the prices could peek without the check noticing. Rules are now built from the data they're given, so the check can rebuild them without the future.

### Phase 5: The run loop

- [ ] The five skills in `.claude/skills/`.
- [ ] Daily report and trade-file templates.
- [ ] Notification channels and both approval modes.

*Done when:* a manual run during market hours produces a journal entry, updated company notes, at least one validated or rejected proposal, a report on every enabled channel, and a pushed commit.

### Phase 6: Manual paper trading (about two weeks)

- [ ] The owner starts each run and watches. Fix what breaks. Tune run size to fit usage limits.
- [ ] Switch Alpaca market data to the real-time options feed at the start of this phase, so quotes and fills are as realistic as paper allows.

*Done when:* five consecutive runs finish without manual fixes.

### Phase 7: Scheduled paper trading

- [ ] Set up the run as both a cloud scheduled task and a desktop scheduled task; the owner picks one to enable.
- [ ] Cloud: custom network allowlist for the broker and data hosts, keys stored as network secrets, prompt tells the run to push to the main branch.
- [ ] Desktop: permission mode set so runs don't stall on prompts; the "which actions does the clock allow" check from section 8 verified against a late catch-up run.
- [ ] Exit protection between runs (resting orders or the monitor script).

*Done when:* ten consecutive scheduled runs complete, and a simulated failure (bad key, market holiday) fails closed and notifies.

### Phase 8: Learning and evaluation

- [ ] Post-trade and weekly reviews running; scorecard committed weekly.
- [ ] Owner reads `lessons.md` weekly and can veto entries.

### Gate A: paper → live with $500 to $1,000

Starting criteria for the owner to edit. All must hold:

- At least 6 weeks of scheduled paper runs and at least 40 closed trades. Only trades in strategies the planned live account can trade count (owner's decision, 2026-11-25). Until Schwab confirms what a cash account allows, that means `long_call` and `long_put` only.
- No risk-rule bypass, ledger mismatch, or executor bug in the last 3 weeks.
- The 10% drawdown halt was not hit during the counted period. If it is hit, the 6-week and 40-trade counts restart from zero once the owner resets the halt (owner's decision, 2026-11-25).
- Positive expectancy on the **pessimistic** ledger, over every trade in the counted strategies since paper trading began. A restart of the counts does not drop earlier trades from this test. Other strategies are scored separately.
- The owner can explain, in their own words, each strategy the agent used.

Forty trades is still a small sample. This gate mainly shows the system behaves; it does not prove the strategy has an edge.

### Phase 9: Schwab and live preparation

- [ ] Schwab adapter behind the same interface; `scripts/schwab_auth.py` for the login flow.
- [ ] Token handling: refresh the access token automatically; warn the owner two days before the 7-day refresh token expires; fail closed if it lapses.
- [ ] **Move the executor out of the agent's session.** A separate process holds the Schwab credentials, reads approved proposals from the repo, validates, and submits. The agent's environment has no live trading credentials.
- [ ] Run in `shadow` mode against Schwab for at least a week: real quotes, orders built but not sent. Compare with what Alpaca paper would have done.
- [ ] `live_tiny` profile active, `approval.required: true`.

### Gate B: $500 to $1,000 → $10,000 (still approving each trade)

- At least 4 weeks and 15 live trades; fills in line with the pessimistic ledger's assumptions; no operational incidents; weekly re-login working smoothly.

### Gate C: per-trade approval → automatic within limits

- The owner decides. Suggested evidence: a run of approved trades where the owner changed nothing, plus a clean operational record. After the switch, every execution is still reported the moment it happens, and `trader halt` remains one command away.

## 11b. Review by Codex, 2026-11-25

An independent read-only review of this plan (Codex CLI). What each point means for us:

| # | Finding | What we're doing |
|---|---|---|
| 1 | The first paper order should be one supervised long option, watched through to its close, and kept out of Gate A | Adopted: that's the plan for the first market day |
| 2 | The rules can trap a position: a halt blocks closes, same-day closes are refused even when the stop fires, and entry orders could fill after a halt | Entries are now cancelled on any automatic halt. **Owner decided (2026-11-25):** closes that reduce risk are allowed during a drawdown halt and on the day a trade opened. Other halts still block everything |
| 3 | Spreads and condors carry assignment risk the payoff math doesn't cover | **Owner decided (2026-12-01):** single calls and puts only until one supervised spread has gone through and an assignment drill has been run. A dividend rule is needed before spreads return. **Update 2026-12-23:** the owner allowed one supervised put credit spread. The dividend rule is built, and the assignment drill has been run on pretend data (`tests/test_assignment_drill.py`, steps in `kb/trading/assignment.md`). The drill found that an option left over after an assignment couldn't be closed, because the program got the direction of the money wrong; fixed. Spreads stay paused otherwise |
| 4 | A cloud run could place an order and die before pushing, so a fresh copy wouldn't know about it | Reconcile now halts on any open order at Alpaca that our records don't know about. Phase 7 needs one durable executor shared by every run |
| 5 | The 10% halt is a trigger, not a ceiling. Five $400 trades could lose $2,000 (20%) before the next check | Say this plainly in reports. Phase 9: the owner agrees the dollar limits for `live_tiny` before live use |
| 6 | Closed-trade results can look fine while losing trades are still open; one snapshot a day misses drops in between | Phase 8: report realized and unrealized results together, mark open trades at what they'd sell for, and say how often equity is sampled. Model missed fills and fees |
| 7 | History tests can't undo a stock list picked today, or show that every leg of a spread could really be traded | Phase 4b already compares with random picks; label such tests exploratory and record what data was missing |
| 8 | Five supporting trades can be one market move; repeated gate checks can catch a lucky stretch | Phase 8: count overlapping trades as one, and fix evaluation dates in advance |
| 9 | Live approval needs an identity only the owner has | Phase 9, as planned |
| 10 | The plan's example shows the expiry breakeven, but we sell earlier | Reports show both: the expiry breakeven, and "worth selling for more than you paid" |

A separate code review found 17 defects; 15 were fixed on 2026-11-25. The two not taken: closes skipping the liquidity check is deliberate, so a close isn't trapped; and an agent recording session approvals is a known limit until Phase 9.

## 12. External facts checked on 2026-11-22

Re-verify before depending on any of these.

- **Schwab's API has no paper trading.** It supports live trading only. thinkorswim paperMoney is not reachable through the API.
- **Schwab tokens:** the access token lasts 30 minutes and the refresh token 7 days, after which a manual browser login is required. Fully unattended live trading on Schwab therefore needs a weekly human step. https://schwab-py.readthedocs.io/
- **Schwab Trader API, Individual** is for the developer's own self-directed account. https://developer.schwab.com/
- **Alpaca paper options:** enabled by default in paper, including multi-leg strategies. Live requires an application. https://docs.alpaca.markets/docs/options-trading
- **Alpaca market data:** the free Basic plan gives an indicative options feed with trades delayed 15 minutes. Algo Trader Plus ($99 per month) gives the real-time OPRA feed. Data access depends on the subscription, not on paper versus live. https://docs.alpaca.markets/docs/about-market-data-api
- **Alpaca MCP server:** official, defaults to paper, and has a toolset filter that can limit it to read-only data. https://github.com/alpacahq/alpaca-mcp-server
- **Paper fills are simulated** at Alpaca and can differ from live in price, liquidity, and timing.
- **Day-trading rule:** FINRA removed the pattern day trader designation and its $25,000 minimum effective June 4, 2026, replacing them with intraday margin standards. Brokers have until October 20, 2027 to phase the change in, so check what Alpaca and Schwab currently enforce. This plan avoids same-day round trips regardless.
- **Cloud scheduled tasks:** available on Pro, Max, Team, and Enterprise. Minimum interval one hour. Each run is a fresh clone, pushes to a `claude/` branch unless the prompt says otherwise, and uses the environment's network allowlist. Runs scheduled exactly on the hour can start several minutes late. https://code.claude.com/docs/en/routines
- **Desktop scheduled tasks:** run only while the app is open and the computer is awake. After a missed slot, exactly one catch-up run fires when the computer wakes. https://code.claude.com/docs/en/desktop-scheduled-tasks
- **Remote Control and cloud sessions** need a claude.ai subscription login; API keys don't work for them.

Added 2026-11-25:

- **Cloud run secrets:** environment variables can be read inside the session. Network secrets are added to requests by a proxy as an HTTP header, so the session never sees the value. Alpaca needs two headers; test that `alpaca-py` works this way in Phase 7. A Slack webhook is a secret URL, not a header, so it would have to be an environment variable. https://code.claude.com/docs/en/cloud-environments
- **Cloud run overlap:** the docs don't say what happens if two runs overlap. A local lock file can't protect separate clones, so the one-writer rule in section 5 needs a lock that lives in the remote repo.
- **Cloud run limits:** the minimum interval is still one hour. Runs draw on normal subscription usage. Anthropic's launch blog post gave 5 runs a day on Pro and 15 on Max; the current docs don't repeat those numbers.
- **Alpaca option orders:** stop and stop-limit are accepted for single-leg options only, not for multi-leg orders. Spreads therefore can't have a resting stop at Alpaca. https://docs.alpaca.markets/docs/options-trading
- **Alpaca paper balance:** the default is $100,000. The owner was able to set $10,000 in the dashboard, and the account reports options level 3. https://docs.alpaca.markets/docs/paper-trading
- **Alpaca paper activity delay:** assignment activity shows up in the Activities endpoint the next day, although positions and balances update at once.
- **Alpaca history, checked with the owner's free paper keys:** daily stock bars from January 2016; daily and one-minute option bars, based on actual trades, from at least 2024-02-01, including expired contracts; past option trades. Not found: past option bid and ask prices. Past open interest and greeks weren't checked.
- **Schwab spreads:** Schwab's own form says spreads can only be held in a margin account, with Level 2 approval. A cash account could trade long calls and puts, but not spreads. Seen in search results only; confirm with Schwab before Phase 9.

## 13. Questions to ask the owner before Phase 1

1. Does "3 to 10 days" mean how long a trade is held, or how many days until the option expires? These lead to very different trades, and `entry_dte_range` depends on the answer.
2. Is the Schwab account a cash or margin account, and which options approval level does it have or will it apply for? Spreads usually need a higher level than buying calls and puts.
3. Which operating system is the build machine, and will it be the machine that runs desktop scheduled tasks?
4. Which notification channels should be on from day one?
5. Review the starting numbers in `risk_limits.yaml`. Which should change?
6. Review the Gate A criteria. Which should change?
7. Are there stocks or sectors the agent must never trade, for example the owner's employer?

### Owner's answers (2026-11-25)

1. Hold 3 to 10 trading days, using options that expire 21 to 45 calendar days out at entry. `entry_dte_range` is [21, 45].
2. Cash account when the time comes. Schwab is deferred; paper only for now.
3. Cloud runs.
4. Slack.
5. Per-trade limit raised from 2% to 4% ($400 on $10k) on 2026-11-25, with the ceiling in code raised to match. No other number changed. One full loss trips the 3% daily stop, and three reach the 10% halt. Two changes agreed: wheel strategies and holding stock are off in `paper_10k`, and the close-before-expiry rule covers short legs too.
6. Gate A explained. Agreed: hitting the 10% halt restarts the 6-week and 40-trade counts, and only strategies the live account can trade count toward the 40 trades and the expectancy test. The halt and no-bypass criteria still cover all trading.
7. Changed 2026-11-25: the animals/food exclusion is dropped. The agent trades only the 50 tech, health, pharma and energy companies listed in `config/universe.yaml`. No limit on how many trades can be in one sector (owner's choice); most usable names are tech, so they tend to move together.
8. Extra question, who is the owner: the person building this repo. The Alpaca account is in their name and the Schwab account will be too.
9. Extra question, Claude plan: Max now, possibly Pro later. Keep runs small enough to fit Pro.

## 14. Things the owner should know that code can't fix

- Most retail options traders lose money, and long options can lose their entire premium.
- $100 a day on $10,000 is about 1% a day. Treat the gap between that and what the agent achieves as information, not as a reason to raise risk.
- Frequent short-term trading has tax consequences. Ask a tax professional before going live.
- Nothing in this repo is financial advice. The agent's research can be wrong, and its paper results will look better than live results.
