# Strategy — BTC Ledger (btc-ledger/v1)

Simulation only: the bot trades 1 BTC of paper money inside the make.fun
harness ledger. No real trading, no funds, no network, no API keys.

## Goal

Score = final BTC × (1 − worst drawdown). Keeping BTC and staying shallow
both matter, and with a 0.3% fee (0.6% round trip) plus a 20%-of-holdings
minimum trade size, churn is fatal. The bot therefore trades rarely,
concentrated, and drawdown-first. The final window is recorded after
entries close, so every decision is causal — only candles already
received are used; there is no lookahead and no practice-window replay.

## Market model kept by the bot

The bot mirrors the harness ledger exactly in integer pBTC: total
holdings E = BTC balance + positions at latest close; a buy/sell of N%
means floor(E × N / 100) of value; orders fill at the asset's next candle
open with a 0.3% fee (rejected on a gap or on the last step). Keeping this
mirror means every emitted order is one the harness will accept.

## Entries (per asset, on that asset's candle line)

At most 3 concurrent legs (the traded universe is ETH, SOL, RAY vs BTC).
Two causal legs, both behind a fee-aware hurdle (plausible move must
clear 2× the round-trip fee) and a volatility-extreme filter:

- **Dip leg:** drawdown ≥2.5% from the 24-candle high, z-score ≤ −1.2,
  RSI ≤ 42, two consecutive green closes (confirmed reversal), a
  non-collapsing trend gate, and either a strong regime or true
  capitulation (dip ≥6% and RSI ≤30).
- **Breakout leg:** Donchian-20 breakout, ROC(12) > 0, RSI in [50, 72],
  fast EMA above slow EMA with a rising slow-EMA slope, z-score ≤ 1.8
  (overextension filter), and breadth ≥40% of known assets in uptrend.

Sizing is inverse-ATR around 27% of holdings, clamped to [20%, 40%] per
asset and ≤80% deployed overall. A 4-candle cooldown follows any trade
on the asset; a losing exit blocks re-entry for 12 candles.

## Exits

−6% hard stop, −3% single-candle shock exit, −5% trailing stop once in
profit, trend-break exit (fast EMA below slow EMA and price below slow
EMA), +8% partial take-profit (sell half the position's value), a
64-candle timed exit when the gain has not cleared the round-trip fee,
and a dust close for residual positions under 5% of holdings. Positions
still open at the end are closed by the harness itself at the latest
close.

## Drawdown governor

On peak holdings: past 4% drawdown new sizes halve, past 7% entries are
blocked, past 10% open legs are liquidated to BTC and entries halt.

## Eligibility fallback

An entry needs at least one filled trade to take a prize. If no trade
has filled by an asset's 200th candle and the asset is in a mild uptrend
(close above slow EMA), the bot takes one minimum-size (20%) leg; the
normal exit rules then apply.

## Determinism

Pure Python stdlib, no randomness, no wall clock, no network. The same
candle lines always produce the same decision lines, so the harness's
two executions agree byte for byte.
