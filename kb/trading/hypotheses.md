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
| H-003 | Cheap options beat expensive ones | **Failed** first test, 2026-12-01 | – | – |
| H-004 | Selling expensive options with a limit | Untested | 0 | 0 |
| H-005 | Drift after an earnings surprise | Untested | 0 | 0 |
| H-006 | Debit spreads beat single options for the same view | Untested | 0 | 0 |
| H-007 | The agent's research beats random | Untested, paper only | 0 | 0 |
| H-008 | Recent losers bounce, traded with calls | **Failed** on history, 2026-12-01 | – | – |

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
- **First test (written 2026-12-01, before any test):** options from February 2024, with the
  weekly option study described below. Each Monday, for every eligible stock, take the call
  nearest the stock's price that expires 21 to 45 days later. Its implied volatility comes from
  Monday's 3:30-4:00 PM average option price and the stock's average price over the same half
  hour. Rank by 21-day realized volatility divided by that implied volatility. Buy the top 3
  calls on Tuesday and hold 10 trading days.
- **Wrong if:** at a 3% price gap its average result after costs isn't above zero, or random
  calls do as well more than 5% of the time, or it loses money at a 6% gap.
- **Known weakness:** the implied volatility ignores dividends and early exercise.
- **Result, 2026-12-01** (test 10, explore period, February 2024 to September 2025):
  167 calls averaged **+11.3%** per trade at a 3% gap and +8.1% at 6%. Random calls averaged
  +5.3% and +2.2%. Random runs did as well **14.9%** of the time, and the limit was 5%.
  **Failed** by the rule written above. The lead over random is about 6 points, and luck
  explains a lead that size about one time in seven.
- **Why that isn't proof either way:** with about 170 trades, random runs spread so widely that
  only a lead of roughly 10 points per trade would pass. A smaller real edge would be missed.
  Under the rules, H-003 isn't retried on the same data with changes. A new version needs its
  own entry and its own test.
- **Hypothesis, not a lesson:** past earnings dates aren't in the study, so it includes trades
  held through earnings, which the agent never makes. Stocks that just jumped on earnings have
  high realized volatility and falling implied volatility, so H-003's top picks may be mostly
  those. That would need checking before any new version.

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

## H-008 Recent losers bounce, traded with calls

- **Idea:** H-001's picks, bought as calls instead of stock.
- **Basis:** H-001 found a small bounce in stock prices (+0.20 points per 5 days, 2016 to 2025),
  well under what a call needs. Its 2025 data overlaps the option check period, so that period
  isn't fully independent evidence here.
- **First test (written 2026-12-01, before any test):** the weekly option study below. Each
  Monday, rank eligible stocks by their 5-day fall to Monday's close. Buy the call nearest the
  stock's price, 21 to 45 days out, for the 3 biggest fallers on Tuesday; hold 5 trading days.
- **Wrong if:** same test as H-003.
- **Expectation:** it will probably fail.
- **Result, 2026-12-01** (test 9, explore period): 238 calls averaged **-3.2%** per trade at a
  3% gap and -5.7% at 6%. Random calls averaged +1.7% and -1.3%. Random runs did as well 88% of
  the time. **Failed** on every count. Calls on the week's biggest fallers did worse than random
  calls.

## D-002 Random calls and puts (a baseline, not an idea)

- **What:** how much a call or put chosen at random from the screen gains or loses under the
  owner's rules, at a 3% and a 6% price gap, in the weekly option study below.
- **Why:** this is the bar every option idea must clear.
- **Result, 2026-12-01** (test 8, explore period, February 2024 to September 2025, 85 weeks).
  Average per trade for random picks, after the price gap:

  | | 3% gap | 6% gap | Middle 90% of random runs (3% gap) |
  |---|---|---|---|
  | Calls, 5 days | +1.5% | -1.4% | -5.1% to +8.1% |
  | Calls, 10 days | +3.6% | +0.5% | -6.4% to +14.4% |
  | Puts, 5 days | -4.3% | -7.1% | -10.0% to +1.3% |
  | Puts, 10 days | 0.0% | -2.8% | -10.5% to +10.3% |

  About a third of random trades made money; the winners were larger than the losers. Calls did
  better than puts because stocks mostly rose in this period, not because calls are better.
  The fixed scramble that stood in for an idea landed among the random runs in all 8 cases
  (random did as well 6% to 90% of the time), so the comparison looks fair.
  Test 7 ran the same baseline on the code before the review fixes and is superseded.

## The weekly option study (how H-003, H-008 and D-002 are tested)

- **Decisions** use only what was known at Monday's close. **Entries** are Tuesday at the average
  traded price from 10:00 to 10:30 AM New York time. If nothing trades then, the first trade
  later that day; otherwise no trade.
- **Exits** use the same half hour, 5 or 10 trading days later, and never later than the last
  trading day before expiry. If nothing trades, the position is held until a real trade, and
  counted as worthless if none comes before expiry.
- **The owner's rules apply:** single calls only, at most $400 per trade, 21 to 45 days to expiry,
  Monday's option volume at least 100, at most 3 new and 5 open trades, one per stock.
- **A 3% price gap** is charged on top of the average price, and the test is repeated at 6%.
- **The yardstick** is 1,000 runs that pick at random from the same Monday's candidates, with the
  same counts and limits. The result counts only if random runs do as well 5% of the time or
  less.
- **Limits:** the 50 stocks were chosen in November 2026, so conclusions apply to these 50 only.
  A trade at the average price isn't a guaranteed fill.
- **Changes on 2026-12-01, after a review and before any H-003 or H-008 result:**
  - The option is the nearest of the three strikes closest to the stock's price that traded at
    least 100 contracts on Monday. The contract list includes strikes added later, which had no
    volume that day.
  - Stock volume is counted in shares as traded, not adjusted for later splits.
  - A stock that splits during the hold is left out that week; the option's price can't be
    followed across a split.
  - Implied volatility uses only the 3:30-4:00 PM prints. No fill uses a print at or after 4 PM.
  - Exits never use prices from after the period. If it ends before a trade, the outcome is
    unknown and the trade isn't taken.
  - Random runs pick from the candidates the idea ranked, so an idea that leaves some out (for
    example, those with no implied volatility) is compared fairly.
  - Every Monday needs room for a 10-day hold inside the period, so all ideas use the same weeks.

## Not being tested, and why

- **Options bought just before earnings:** we don't hold through earnings.
- **Option momentum:** reported as close to zero after the price gap.
- **Anything needing straddles, naked options or stock:** not allowed.
