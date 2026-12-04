# Strategy

## Idea

Trend-following with drawdown control, one asset at a time. Crypto priced in
BTC trends in multi-hour runs and then reverses; the score multiplies the
final BTC by one minus the worst drawdown, so the bot only trades when a
trend is confirmed, risks a bounded share of holdings on each entry, and
exits promptly when the trend breaks. In the practice window the naive
momentum baseline overtrades (440 fills, score 0.621) while holding scores
1.000 but takes no prize; this bot makes 7 fills and scores 1.051.

## Signals (per asset, ETH / SOL / RAY, independent)

All prices are the BTC-quoted closes from the input lines, kept as exact
integers for the ledger and as floats only for the two EMAs.

- **Fast EMA** over 12 candles (3 h) and **slow EMA** over 32 candles (8 h).
- **Momentum**: the close must be at least 1.2% above the close 8 candles
  ago. This is the main filter: it keeps the bot out of flat, choppy
  markets where the 0.3% fee per trade would bleed it.
- **Entry**: buy when the fast EMA is above the slow EMA, the close is above
  the fast EMA, and the momentum filter passes. One entry per trend per
  asset, 35% of total holdings. No new entries in the last 12 steps of the
  window (3 h), where a fill would have no time to pay for its fee.
- **Exit**: sell 100% when the fast EMA crosses back below the slow EMA, or
  when the close falls 5% below the highest close since entry (trailing
  stop). The stop never fired in the practice window; it is insurance for a
  sharp reversal in the final window.

## Position sizing and the internal ledger

The bot mirrors the replay's ledger in exact integer pBTC arithmetic: it
tracks its BTC balance and each position's quantity, applies each pending
order at the next candle's open (0.3% fee, floor divisions), and computes
total holdings E = BTC balance + positions at their latest closes. A buy
spends floor(E × 35 / 100), capped at the BTC balance less the spend of
other buys still waiting to fill, so an order is never rejected for
insufficient funds. A sell always sells the whole position (pct 100). While
an order is waiting to fill, the bot holds on that asset's lines.

## What it does not do

- No shorting, no leverage, no martingale: at most one open position per
  asset, 35% of holdings each, so at most ~105% of holdings is ever at
  risk and usually far less.
- No lookahead: every decision uses only candles already received.
- Fully deterministic: no randomness, no clock, no network, no file I/O.
  Two runs on the same candles give identical decisions on every line.

## Practice-window results (local replay, exact integer rules)

Simulator: my own Python replay of `sim/btc-ledger/ledger.ts`
(BTC-quoted candles from the kit's practice dataset, fills at next open,
0.3% fee, equity curve and score exactly as the rules state). Sanity
checks: the hold baseline scores exactly 1.000000 BTC with 0 drawdown and
0 trades; the kit's momentum-python baseline scores 0.620892 with
0.787967 final BTC and 212,032 ppm drawdown.

| bot | score (BTC) | final BTC | worst drawdown (ppm) | filled trades |
| --- | --- | --- | --- | --- |
| this bot | 1.050548 | 1.071353 | 19,419 | 7 |
| momentum baseline | 0.620892 | 0.787967 | 212,032 | 440 |
| hold baseline | 1.000000 | 1.000000 | 0 | 0 |

Parameter choice: a sweep over EMA lengths, momentum lookback/threshold,
stop distance and buy size, keeping the most robust region rather than the
single peak (buy 30–40% and momentum threshold 0.8–1.5% all score within
~0.005 of each other; the chosen point sits in the middle of that plateau).
Split-half check on the practice window: first half 0.987, second half
1.049 — the edge comes from catching the window's real trends, and the
bot gives a little back in flat stretches, which the momentum filter
limits.
