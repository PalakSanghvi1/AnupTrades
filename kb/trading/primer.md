# Options: a beginner's guide

Written for someone new to options. Words in **bold** are in the [glossary](glossary.md).
This explains how options work. It isn't advice about what to buy.

## What an option is

An option is a contract about a stock. It has a fixed price (the **strike**) and an end date
(the **expiry**). One contract covers 100 shares, so a price of $2.00 means $200.

- A **call** gives the buyer the right to *buy* 100 shares at the strike. It gains when the
  stock rises.
- A **put** gives the buyer the right to *sell* 100 shares at the strike. It gains when the
  stock falls.

The buyer pays the **premium** and can never lose more than that. The seller receives the
premium and takes on an obligation, which is why this project only sells an option when it
also buys another one that limits the loss.

## One example, all the way through

A stock trades at $50. A call with a $50 strike, 31 days from expiry, costs $2.00.

- **You pay:** $200. That is the most you can lose.
- **Breakeven at expiry:** $52.00, the strike plus what you paid.

| Stock price at expiry | Option is worth | Your result |
|---|---|---|
| $48 | $0 | lose $200 |
| $50 | $0 | lose $200 |
| $51 | $100 | lose $100 |
| $52 | $200 | break even |
| $54 | $400 | make $200 |

Look at the $51 row. The stock went up and the option is **in the money**, but you still lost
half of what you paid. Being right about direction isn't enough. The stock has to move far
enough, soon enough.

## Four things that move an option's price

1. **The stock price.** **Delta** says roughly how much the option moves when the stock moves
   $1. A delta of 0.50 means about 50 cents per share.
2. **Time.** Options lose value every day, even if nothing happens. This is **time decay**
   (theta). It speeds up near expiry, and it's why we don't buy options that expire in a few
   days.
3. **Expected movement.** **Implied volatility** is how much movement the price assumes. When
   it drops, options get cheaper even if the stock stands still. It usually drops right after
   earnings.
4. **The price gap.** You buy at the **ask** and sell at the **bid**. The gap between them is
   a cost you pay every time.

## The hurdle

Before an option can make money, the stock has to make up for time decay and the price gap.
This table is from a simple model: a $100 stock with 30% volatility, a 30-day option, bought
at the ask and sold at the bid. It shows how far the stock must **rise** just to break even.

| Price gap | Held 3 days | Held 5 days | Held 10 days |
|---|---|---|---|
| 2%: single call | 0.6% | 0.9% | 1.8% |
| 2%: call spread | 0.6% | 0.7% | 0.9% |
| 5%: single call | 0.8% | 1.1% | 2.0% |
| 5%: call spread | 1.3% | 1.3% | 1.4% |
| 10%: single call | 1.1% | 1.5% | 2.3% |
| 10%: call spread | 2.7% | 2.6% | 2.3% |

Three things to take from it:

- **Waiting is expensive** for a single option: the hurdle triples from 3 days to 10.
- **Spreads suffer less from waiting, but more from wide gaps,** because you pay the gap twice.
- **A small edge isn't enough.** If an idea predicts a stock will rise 0.3% in a week, buying
  options on it loses money on average, even if the idea is right.

Real options differ from the model. Treat the table as a feel for size.

## Buying one option, or a spread

- **Single call or put:** simple, with no cap on a call's gain. Costs more and decays faster.
- **Debit spread:** buy one option and sell another further away. Cheaper, less time decay, but
  the gain is capped.
- **Credit spread and iron condor:** receive money up front and keep it if the stock stays
  away. You win more often, but a loss is usually bigger than a win.

Each one has its own page in [strategies](strategies/).

## What can surprise you

- **Losing everything you paid is common** with bought options. Size every trade as if it will.
- **Stops don't guarantee a price.** A stock can open far away from where it closed.
- **Expiry:** an option that ends in the money is usually exercised automatically, which means
  buying or selling 100 shares. We close before then.
- **Early assignment:** if we have sold an option, its buyer can use it at any time. On a call
  this is most likely just before the stock pays a dividend. We would suddenly hold (or owe)
  shares. The program halts if that happens.
- **Paper results look better than real ones,** because paper fills are simulated.

## What studies say about people like us

Researchers found that individual investors buying options around earnings lost money on
average, partly because of wide price gaps and overpriced options. See
[research](research.md). The sensible starting assumption is that we have no edge until our own
records show one.
