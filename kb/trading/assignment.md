# If an option we sold is assigned

Only trades with a **sold** option can be assigned, such as a credit spread. A bought call or put
can't. These steps were rehearsed on pretend data on 2026-12-23; they haven't happened for real.

## What it looks like

Take a put credit spread: we sold the $50 put and bought the $45 put. The stock falls to $44, and
the person who bought our $50 put uses it. Overnight, the account:

- **pays $5,000** for 100 shares at $50;
- no longer has the sold $50 put;
- still owns the $45 put.

**While we hold both, the most you can lose doesn't change.** The $45 put lets us sell the shares for
$45 however low the stock goes. So never sell the put first.

**Selling them at different times can lose more than planned.** If the shares go at $43.90 and the
stock then bounces, the put can lose nearly all its value before it's sold. In the rehearsal, that
turned a $385 maximum into a $485 loss. So do steps 2 to 4 below in one sitting.

It's most likely when the sold option is deep in the money or close to expiry. A sold call can also
be assigned the day before the stock's ex-dividend date.

## What the program does by itself

- Notices the next time anything checks the account, and records it.
- **Halts.** Nothing trades until you clear it. Claude can only do research.

## What you do

1. Check at Alpaca that the shares are there and how many.
2. During market hours, sell the shares from your own terminal: `uv run trader close-stock TICKER`.
   Shares owed after a sold call are bought back with the same command.
3. When you're satisfied, clear the halt with `uv run trader resume`.
4. Ask Claude to close the option that's left. It goes through the normal checks.
5. Ask Claude to write it up in the trade's file.

If our records and Alpaca's disagree, step 2 refuses. Then close the shares on Alpaca's website and
ask Claude to look into the difference before clearing the halt.

## Not known yet

- Whether Alpaca reports the number of shares with the sign we expect. If it doesn't, the records
  won't match, trading halts, and nothing is sent.
