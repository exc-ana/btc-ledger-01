# STRATEGY.md — BTC Ledger bot

## What the bot does

A mean-reversion swing trader on ETH, SOL and RAY quoted in BTC, on 15-minute
candles. It starts with 1 BTC of paper money and answers one decision per
candle line: `hold`, `buy` or `sell` with a whole percent of total holdings.

## Why mean reversion, not momentum

On the practice window (1–4 Dec 2026, 288 steps) the 15-minute log returns of
all three pairs show slightly *negative* lag-1 autocorrelation (ETH −0.13,
SOL −0.16), so chasing the last candle's direction loses: the kit's own
momentum baseline scores 0.621 BTC on the practice window, far below holding
(1.000 BTC). Short pullbacks tend to revert within a few candles, so the bot
buys dips and sells rips instead.

## Entry

Per asset, a dip signal requires **both**:

- the close is at least **1.0% below its 24-step (6-hour) moving average**, and
- the close has fallen at least **0.8% over the last 4 closes** (a real dip,
  not a slow drift).

Size depends on the medium-term trend (12-step MA vs 48-step MA):

- trend up (fast MA ≥ slow MA): buy **50%** of total holdings;
- trend down: the entry is **blocked** — in a downtrend, dips keep falling.

One exception: if no order has ever filled by step 250, the next dip is taken
at the minimum 20% even with the trend filter failing, because an entry with
no filled trade ranks below every entry that traded and takes no prize.

No new entries in the last 16 steps of the window. Never more than one
pending order per asset; no decision is made while an order is waiting to
fill.

## Exit (sell 100%)

The first of these that fires:

- **profit target:** close ≥ entry fill price × 1.025 (+2.5%);
- **mean reversion complete:** close ≥ 24-step MA × 1.004;
- **stop-loss:** close ≤ entry fill price × 0.988 (−1.2%);
- **trailing give-back:** close ≤ best close since entry × 0.990 (−1.0%);
- **maximum hold:** 96 steps (24 hours).

## Drawdown guard

The bot mirrors the replay's fill rules exactly (an order decided on a line
fills at the open of the asset's next candle, 15 minutes later), so it always
knows its BTC balance, its positions and its total equity. If mirrored equity
falls more than **1.0%** below its peak, it liquidates every position at once
and pauses new entries for 8 steps.

## What it does not do

- No network access, no live data, no randomness, no wall-clock time. All
  decisions come from the candle stream itself plus fixed parameters.
- No float is used in any ledger-critical computation: prices, quantities,
  spends and fees are exact integers (pBTC), the same arithmetic the
  replay uses. Floats appear only in fixed threshold comparisons on
  log-ratio-style moving averages, computed from the same integer inputs in
  the same order, so two runs are byte-identical.
- It never trades BTC itself (BTC is the quote: always 1) and never holds
  more than the three listed assets.

## Practice-window results (kit dataset, 1–4 Dec 2026)

| Entry | Score (BTC) | Final (BTC) | Worst DD | Trades |
|---|---|---|---|---|
| This bot | **1.003655** | 1.010228 | 0.65% | 4 |
| Hold (no trades) | 1.000000 | 1.000000 | 0% | 0 |
| Kit momentum baseline | 0.620892 | 0.787967 | 21.20% | 440 |
| Buy & hold ETH 100% | 1.068868 | 1.088573 | 1.81% | 1 |

Buy & hold scores higher *on this one window* because all three pairs rose
7–10% vs BTC over those three days — but it is a directional bet: on a
mirrored copy of the same window (same volatility, opposite drift) it scores
0.822, while this bot scores 0.993 there and 1.004 / 1.002 on the two halves
of the practice window. The parameters were chosen for the best worst case
across the practice window, its two halves and the mirrored window, not for
the best score on the practice window alone.

## Determinism

Two subprocess runs over the full practice window produce byte-identical
decision streams (SHA-256 `aee41d88…8123ad`, 864 lines, 2 buys, 2 sells,
exit code 0, no stderr). The kit's own TypeScript harness (`runLedger`)
replaying those decisions gives the identical score.
