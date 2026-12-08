# Debit spread

> **Paused** (owner, 2026-12-01). The agent can't trade this until one supervised spread has
> gone through cleanly and an assignment has been rehearsed. Kept here for when it returns.

Buy one option and sell another of the same kind and expiry, further away. The one you sell pays
for part of the one you buy.

## Example

Stock at $50. Buy the $50 call for $2.00 and sell the $55 call for $0.95. Net cost $1.05.

```yaml
strategy: debit_spread
price: 1.05
legs:
  - {side: buy, type: call, strike: 50, qty: 1}
  - {side: sell, type: call, strike: 55, qty: 1}
max_loss: 105
max_gain: 395
breakevens: [51.05]
```

- **Most you can lose:** $105, what you paid.
- **Most you can make:** $395, the $5 width minus the cost, if the stock is at $55 or more at
  expiry.
- **Breakeven at expiry:** $51.05.

With puts it works the same way for a fall: buy the higher strike, sell the lower one.

## When it fits

- You expect a moderate move, not a huge one.
- A single option would cost more than the limit. Many more of our stocks fit as spreads.
- You may need to wait several days. Spreads lose less to time decay.
- **Both** options have small price gaps. You pay the gap twice going in and twice coming out.

## How it goes wrong

- **The stock goes nowhere.** You still lose, only more slowly.
- **A big fast move pays less than you'd expect.** Before expiry a spread is worth less than its
  width, so the full gain usually isn't there in 10 days.
- **Wide gaps.** At a 10% gap, the hurdle is more than twice as high as at 2%.
- **Early assignment** of the option you sold, most likely just before a dividend if it's a call.
  Trading halts, and you'd close the shares yourself with `trader close-stock`.

## Getting out

- Close both legs in one order. The program refuses to close only one.
- Plan with the real closing price: the bid of the leg you own minus the ask of the leg you sold.
- Close well before expiry. The rules require at least a day before.

## Our limits

- Maximum loss at most 4% of the account. 21 to 45 days to expiry. No earnings near.
- Needs options level 3. Doesn't count toward Gate A until Schwab confirms a cash account can
  trade spreads.
