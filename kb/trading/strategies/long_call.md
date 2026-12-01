# Long call

Buy one call. You want the stock to rise, by enough, soon enough.

## Example

Stock at $50. Buy the $50 call, 31 days out, for $2.00.

```yaml
strategy: long_call
price: 2.00
legs:
  - {side: buy, type: call, strike: 50, qty: 1}
max_loss: 200
max_gain: null
breakevens: [52.00]
```

- **Most you can lose:** $200, all of what you paid.
- **Most you can make:** no fixed maximum.
- **Breakeven at expiry:** $52.00.

## When it fits

- You expect a rise that's bigger than the hurdle in the [guide](../primer.md).
- You expect it within days, not weeks, and there's a reason for the timing.
- Implied volatility isn't unusually high. High means you're overpaying for movement.
- The price gap is small.

## How it goes wrong

- **The stock goes nowhere.** Time decay takes most of the loss. This is the usual way to lose.
- **You're right, but too late.** The move comes after you're out.
- **Implied volatility drops.** The option loses value even though the stock held up.
- **A gap down overnight.** No stop helps. The most you can lose is still what you paid.

## Getting out

- Write the profit plan, the stop and the time stop before buying. The time stop is at most 10
  trading days away.
- Sell at the bid with a limit order. Plan with the bid, not the mid.
- If the reason for the trade is gone, close it. Hoping isn't a reason to stay.
- A trade can be closed the day it opened, so a bad first day can be cut short. A gap at the
  open still can't be stopped.

## Our limits

- At most 4% of the account ($400 on $10,000), counted as the full price paid.
- 21 to 45 days to expiry when bought.
- No earnings expected before the planned exit, or within 5 days after it.
- Needs options level 2. Counts toward Gate A.
