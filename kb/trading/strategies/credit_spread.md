# Credit spread

> **Paused** (owner, 2026-12-01). The agent can't trade this until one supervised spread has
> gone through cleanly and an assignment has been rehearsed. Kept here for when it returns.

Sell one option and buy another of the same kind and expiry, further away, for money up front. You
want the stock to stay away from the option you sold.

## Example

Stock at $50. Sell the $52.50 call for $1.10 and buy the $55 call for $0.40. You receive $0.70.

```yaml
strategy: credit_spread
price: 0.70
legs:
  - {side: sell, type: call, strike: 52.5, qty: 1}
  - {side: buy, type: call, strike: 55, qty: 1}
max_loss: 180
max_gain: 70
breakevens: [53.20]
```

- **Most you can lose:** $180, the $2.50 width minus what you received.
- **Most you can make:** $70, what you received, if the stock is at $52.50 or below at expiry.
- **Breakeven at expiry:** $53.20.

With puts it works the same way for a stock you expect to hold up: sell the higher strike, buy the
lower one.

## When it fits

- Implied volatility is high compared with how much the stock really moves.
- You have a reason to think the stock won't reach the strike you sold.
- No earnings, dividend or other known event is near.

## How it goes wrong

- **Losses are bigger than wins.** Here, one full loss wipes out more than two full wins. Winning
  often isn't the same as making money.
- **A string of small wins feels like skill.** It may just be the rare loss that hasn't happened.
- **Early assignment.** On a sold call it's most likely just before the ex-dividend date. You
  would owe 100 shares while still owning the other call. Trading halts, and you'd close the
  shares with `trader close-stock`.
- **Right at the strike near expiry** you can't know whether you'll be assigned until the next
  trading day.

## Getting out

- Close both legs in one order.
- Taking part of the credit early avoids the risky last days.
- If the stock goes past the strike you sold, the reason for the trade is probably gone.

## Our limits

- Maximum loss at most 4% of the account, and all of it covered by cash.
- 21 to 45 days to expiry. No earnings near. Needs options level 3.
- If a call is sold, no ex-dividend date from tomorrow until 5 days after the planned exit. A sold
  put doesn't have this problem.
- If the sold option is assigned, follow the [assignment steps](../assignment.md).
- Doesn't count toward Gate A for now.
