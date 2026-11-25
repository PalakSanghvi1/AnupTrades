# Long put

Buy one put. You want the stock to fall, by enough, soon enough.

## Example

Stock at $50. Buy the $50 put, 31 days out, for $1.85.

```yaml
strategy: long_put
price: 1.85
legs:
  - {side: buy, type: put, strike: 50, qty: 1}
max_loss: 185
max_gain: 4815
breakevens: [48.15]
```

- **Most you can lose:** $185, all of what you paid.
- **Most you can make:** $4,815, if the stock went to zero.
- **Breakeven at expiry:** $48.15.

## When it fits

- You expect a fall that's bigger than the hurdle in the [guide](../primer.md), within days.
- There's a specific reason, not just "it has gone up a lot".
- Implied volatility isn't already high. It usually jumps when stocks fall, so puts are often
  most expensive exactly when they look most tempting.

## How it goes wrong

- **The stock drifts up or sideways.** Stocks rise more often than they fall, so puts fight that.
- **Buying after the fall.** The fear is already in the price. A bounce plus falling volatility
  can hurt twice.
- **Time decay,** as with a long call.

## Getting out

- Same as a [long call](long_call.md): everything written down first, time stop within 10 trading
  days, sell at the bid, leave when the reason is gone.
- Falls can be fast and then reverse. Decide in advance how much is enough.

## Our limits

- Same as a long call. Needs options level 2. Counts toward Gate A.
