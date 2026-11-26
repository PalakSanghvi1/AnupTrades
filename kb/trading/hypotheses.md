# Hypotheses

Ideas written down **before** they're tested. Nothing here is known to work.

Rules:

- Write the idea, the exact test, and what would prove it wrong, before looking at any result.
- Never edit an idea after testing starts. Retire it and write a new one.
- Keep the count of supporting and contradicting trades up to date, with trade ids.
- Failed ideas stay on the page. They are how we know how many things we tried.
- Every test is compared with the control (H-000) on the same stocks and days, at two cost
  levels, as described in BUILD_PLAN.md Phase 4b.

| Id | Idea | Status | For | Against |
|---|---|---|---|---|
| H-000 | Control: random picks | Yardstick | – | – |
| H-001 | Recent losers bounce | **Failed** on history, 2026-11-25 | – | – |
| H-002 | Recent losers bounce when the market is nervous | Untested | 0 | 0 |
| H-003 | Cheap options beat expensive ones | Untested | 0 | 0 |
| H-004 | Selling expensive options with a limit | Untested | 0 | 0 |
| H-005 | Drift after an earnings surprise | Untested | 0 | 0 |
| H-006 | Debit spreads beat single options for the same view | Untested | 0 | 0 |
| H-007 | The agent's research beats random | Untested, paper only | 0 | 0 |

## H-000 Control: random picks

- **What:** on each day, pick stocks at random from those that pass the screen, pick call or put
  by coin flip, and use the same option selection, sizes, holding period and costs as the idea
  being tested.
- **Why:** any idea has to beat this, not just make money.

## H-001 Recent losers bounce

- **Idea:** stocks on the list that fell most over the last 5 trading days rise more over the
  next 5 than random ones.
- **Basis:** de Groot and others; see [research](research.md). Reported at about 0.29% a week
  for a long-and-short version, in data that ends in 2009.
- **First test:** stock prices only, 2016 onward. Buy the 5 weakest at the next day's open, hold
  5 days.
- **Wrong if:** the average beats the control by less than **0.9%** per 5 days. That is the
  hurdle for a single call with a 2% price gap. A smaller edge may be real, but options can't
  earn it.
- **Expectation:** it will probably fail that test.
- **Result, 2026-11-25** (stock prices, 100 random runs, 0.05% cost each way; tests 4 to 6 in
  [the test log](test-log.jsonl)):

  | Period | Edge over random | Beat random runs |
  |---|---|---|
  | 2016-01 to 2025-09 | +0.20 points | 100 of 100 |
  | 2025-10 to 2026-06 | +0.41 points | 99 of 100 |
  | 2026-07 to 2026-11 | +0.04 points | 54 of 100 |

  **Failed.** A small bounce seems to have existed, but it's well below the 0.9-point hurdle in
  every period, and it disappeared in the most recent months. Not worth trading with options.
  Tests 1 and 2 were run with SPY wrongly allowed as a pick and don't count.

## H-002 Recent losers bounce when the market is nervous

- **Idea:** H-001, only on days when the VIX is above 25.
- **Basis:** Nagel (2012).
- **Needs:** a source of past VIX values, which we don't have yet.
- **Wrong if:** same bar as H-001, or fewer than 100 separate trades exist to judge it.
- **Watch for:** a handful of crises producing the whole result.

## H-003 Cheap options beat expensive ones

- **Idea:** when implied volatility is well below how much the stock has actually moved, bought
  options do better than random bought options.
- **Basis:** Goyal and Saretto (2009).
- **First test:** past option prices from February 2024. Rank stocks by 21-day realized minus
  implied volatility. Compare the top fifth with the control, 10 trading days, same costs.
- **Wrong if:** it doesn't beat the control at both cost levels in the exploring period and
  again in the checking period.

## H-004 Selling expensive options with a limit

- **Idea:** when implied volatility is well above actual movement and no earnings are near,
  credit spreads and iron condors do better than random ones.
- **Basis:** the other end of Goyal and Saretto.
- **First test:** as H-003, with the bottom fifth.
- **Wrong if:** same as H-003, or if one bad week erases more than three months of gains.
- **Watch for:** many small wins hiding a rare large loss.

## H-005 Drift after an earnings surprise

- **Idea:** stocks that jump on earnings keep going the same way for 10 trading days.
- **Basis:** disputed. Martineau finds it gone from large stocks since 2006.
- **First test:** stock prices only, 2016 onward. Enter the day after the report.
- **Wrong if:** it beats the control by less than **1.8%** per 10 days.
- **Needs:** past earnings dates, which the free data may not include.
- **Expectation:** it will probably fail.

## H-006 Debit spreads beat single options for the same view

- **Idea:** for the same stock, direction and day, a debit spread loses less per dollar at risk
  than a single option over a 10-day hold, when price gaps are small.
- **Basis:** the hurdle table in the [guide](primer.md), which is only a model.
- **First test:** pair them on the same random picks, past option prices from February 2024.
- **Wrong if:** the spread isn't better at the lower cost level, or the ranking flips at double
  cost.
- **Why it matters:** it tells us which structure to use, even with no edge in picking. Spreads
  may not be possible in a Schwab cash account.

## H-007 The agent's research beats random

- **Idea:** trades chosen by the agent's research beat the control.
- **First test:** forward paper trading only, control alongside. Past data can't test this,
  because the model may already know how events turned out.
- **Wrong if:** after 40 closed trades in live-tradable strategies, expectancy on the pessimistic
  ledger isn't above the control's.
- **Note:** 40 trades is a small sample. Passing is weak evidence. Failing clearly is stronger.

## D-001 Useless rule (a check of the tester itself)

- **What:** picks stocks by scrambling the date and ticker, so it can't know anything.
- **Wrong if:** it beats or trails the control by more than chance would explain. That would mean
  the tester is broken, not that the rule works.
- **Result, 2026-11-25 (test 3):** fair. Thirty scrambles averaged +0.328% per 5 days against
  random picks' +0.331%. (Test 1 looked unfair; it used one scramble against 20 random runs,
  which is too few, and let SPY be picked.)

## Not being tested, and why

- **Options bought just before earnings:** we don't hold through earnings.
- **Option momentum:** reported as close to zero after the price gap.
- **Anything needing straddles, naked options or stock:** not allowed.
