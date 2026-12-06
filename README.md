# BTC Ledger — Trade Assets, Keep the Most BTC

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/CarmyLevi/makefun-btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/CarmyLevi/makefun-btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Simulation-only BTC-ledger trading strategy (harness `btc-ledger/v1`). No real
trading, no funds, no network, no API keys — pure Python stdlib, deterministic.

## Interface

Wire protocol `agent-fun/btc-ledger/v1`, verified against the competition
kit (`protocol.schema.json`, harness source, Python baseline):

- **Input:** newline-delimited JSON on stdin, one closed 15-minute candle
  per line: `{"asset":"ETH","t":<close ms>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}`.
  Prices are decimal integer strings in pBTC (10⁻¹² BTC) per whole unit;
  volume is always `"0"`. Each step sends one line per asset in the order
  ETH, SOL, RAY — the traded universe is these 3 assets against BTC.
- **Output:** exactly one decision per input line, for that line's asset,
  flushed before the next line is read:
  `{"action":"hold"}` or `{"action":"buy"|"sell","pct":N}` where `pct` is a
  whole percent (20–100) of **total holdings** (BTC balance + positions at
  latest close). Orders fill at the asset's next candle open with a 0.3%
  fee; open positions at the end are closed by the harness itself.
- **Score:** final BTC × (1 − worst drawdown), from 1 BTC of paper money.
  An entry needs at least one filled trade of its own to take a prize.
- The grader runs `python3 -P -s /bot/main.py`; the bot reads until EOF,
  then exits. Nothing is written to stderr.

## Strategy

See [STRATEGY.md](STRATEGY.md). In short: concentrated causal legs,
drawdown-first ("keep the most BTC"). The final window is recorded after
entries close, so every decision is causal — no lookahead, no
practice-schedule replay:

- At most 3 concurrent legs (20% min size + 0.3% fee make churn fatal).
  Two entry types: dip legs (deep dip + z-score + RSI, two-green confirmed
  reversal, strong regime or capitulation gate) and breakout legs
  (Donchian-20 + ROC + RSI band + breadth regime, overextension filter).
- Fee-aware hurdle (edge must clear 2× the 0.6% round trip), inverse-ATR
  sizing around 27% of holdings clamped to [20%, 40%], ≤80% deployed,
  4-candle cooldown, 12-candle block after losing exits.
- Drawdown governor on peak holdings: >4% halves sizes, >7% blocks
  entries, >10% liquidates to BTC. Exits: −6% hard stop, −5% trailing
  stop, +8% partial take-profit, trend-break, −3% shock exit, 64-candle
  timed exit, dust close.
- An exact integer mirror of the harness ledger tracks balances so every
  emitted order is one the harness accepts; an eligibility fallback takes
  one minimum leg by candle 200 if nothing has traded yet.
- Deterministic: no randomness, no wall clock, no network, pure stdlib —
  the harness's two executions agree byte for byte.

## Run it

```sh
python3 main.py --selftest   # synthetic lockstep suites + exact-ledger replay
python3 main.py              # lockstep mode: candle lines in, decisions out
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
