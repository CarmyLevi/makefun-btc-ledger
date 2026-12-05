# BTC Ledger — Trade Assets, Keep the Most BTC

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/CarmyLevi/makefun-btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/CarmyLevi/makefun-btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Simulation-only BTC-ledger trading strategy (harness `btc-ledger/v1`). No real
trading, no funds, no network, no API keys — pure Python stdlib, deterministic.

## Interface

- **Input:** candle data as JSON (file argument, `/input/*.json`, or stdin) or
  CSV fallback. JSON accepts `{"assets": {"ETH": [candle, ...]}, "starting_btc": 1.0}`,
  a bare asset→candles map, a bare candle list, or `{"candles": [...]}`. A candle
  is `{t, open, high, low, close, volume}` (short keys `o/h/l/c/v` also accepted)
  or `[t, o, h, l, c, v?]`. Prices are BTC-denominated.
- **Output:** one JSON action per line on stdout:
  `{"asset": "ETH", "action": "buy"|"sell"|"hold", "pct": <float>, "t": ...}`
  where buy `pct` = % of free BTC spent, sell `pct` = % of position sold,
  hold `pct` = 0. The simulated ledger summary goes to stderr.
- **No input:** emits a single `hold` and exits 0.

## Strategy

Trend + mean-reversion blend with capital preservation first ("keep the most BTC"):

- Fast/slow SMA trend filter on candle closes; z-score mean-reversion entries
  only in the direction of the trend.
- Volatility gate: no entries in the top volatility decile.
- Risk caps: ≤25% equity per asset, ≤60% total deployed, ≥2% minimum trade,
  3-candle cooldown after each trade, 8% hard stop-loss (BTC terms).
- Deterministic: sorted iteration, no randomness, no wall clock, no network.

## Run it

```sh
python3 main.py --selftest      # synthetic candles, determinism + ledger checks
python3 main.py data.json       # or: cat data.json | python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
