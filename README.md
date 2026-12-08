# BTC Ledger bot — "Trade 3 Assets, Keep the Most BTC"

[![make.fun](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/exc-ana/btc-ledger-01/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/exc-ana/btc-ledger-01/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Mean-reversion swing trader for the make.fun BTC Ledger bounty. Starts with
1.0 BTC of paper money and trades ETH, SOL and RAY against BTC on 15-minute
candles (0.3% fee per trade). Score = final BTC x (1 - worst drawdown).

## Strategy

See [STRATEGY.md](STRATEGY.md). In short: buy dips (>=1.0% below the 24-step
moving average, with a >=0.8% 4-step dip) at 50% of holdings while the 12-step
MA is above the 48-step MA; exit on +2.5% profit, MA recovery, -1.2% stop,
-1.0% trailing give-back, or a 96-step max hold. A mirrored-ledger drawdown
guard liquidates and pauses entries if equity falls >1.0% below its peak.

## Verification (practice window 1–4 Dec 2026, 288 steps / 864 lines)

- Score **1.003655 BTC** (final 1.010228 BTC, worst drawdown 0.65%, 4 trades,
  all RAY) — kit momentum baseline scores 0.620892 on the same window.
- Deterministic: two independent runs produce byte-identical decisions,
  SHA-256 `aee41d88587b8d0c8d338006b2d023e749665220cf42bb313ec19064bb8123ad`.
- Cross-checked with the kit's own TypeScript harness (`runLedger`): identical
  score, final, drawdown and trade count.

Practice scores do not predict the final ranking: the final window
(11–14 Dec 2026) is recorded after entries close.

## Run

Python 3 stdlib only, no network, no randomness:

```sh
python3 main.py < candles.ndjson > decisions.ndjson
```

One JSON candle line in per line on stdin, exactly one decision line out per
line on stdout (`{"action":"hold"}` or `{"action":"buy","pct":N}` /
`{"action":"sell","pct":N}`, N = 20–100).
