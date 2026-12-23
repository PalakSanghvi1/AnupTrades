# Iron condor

> **Paused** (owner, 2026-12-01). The agent can't trade this until one supervised spread has
> gone through cleanly and an assignment has been rehearsed. Kept here for when it returns.

Two credit spreads at once: one above the stock and one below. You want the stock to stay in
between.

## Example

Stock at $50. Sell the $47.50 put and the $52.50 call, buy the $45 put and the $55 call. You
receive $0.90 in total.

```yaml
strategy: iron_condor
price: 0.90
legs:
  - {side: buy, type: put, strike: 45, qty: 1}
  - {side: sell, type: put, strike: 47.5, qty: 1}
  - {side: sell, type: call, strike: 52.5, qty: 1}
  - {side: buy, type: call, strike: 55, qty: 1}
max_loss: 160
max_gain: 90
breakevens: [46.60, 53.40]
```

- **Most you can lose:** $160, the wider side's $2.50 minus what you received. Only one side can
  lose at expiry.
- **Most you can make:** $90, if the stock is between $47.50 and $52.50 at expiry.
- **Breakevens at expiry:** $46.60 and $53.40.

## When it fits

- Implied volatility is high compared with real movement, and nothing is scheduled that could move
  the stock.
- You have no view on direction, only that it will stay calm.

## How it goes wrong

- **Any big move, either way.** You're betting against surprises, and surprises are when the
  market is hardest to trade.
- **Four legs, four price gaps,** in and out. This is the most expensive thing we can trade.
- **Early assignment** on either sold option.
- Losses are bigger than wins, as with a [credit spread](credit_spread.md).

## Getting out

- Close all four legs in one order. The program refuses to close only part.
- Don't wait for the last bit of profit.

## Our limits

- Maximum loss at most 4% of the account, and all of it covered by cash.
- 21 to 45 days to expiry. No earnings near. Needs options level 3.
- No ex-dividend date from tomorrow until 5 days after the planned exit, because a call is sold.
- Doesn't count toward Gate A for now.
- Of the five, this is the one to try last.
