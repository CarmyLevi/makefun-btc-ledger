# Strategy — BTC Ledger (btc-ledger/v1), v3

Simulation only: the bot trades 1 BTC of paper money inside the make.fun
harness ledger. No real trading, no funds, no network, no API keys.

## Goal

Score = final BTC × (1 − worst drawdown). Keeping BTC and staying shallow
both matter, and with a 0.3% fee (0.6% round trip) plus a 20%-of-holdings
minimum trade size, churn is fatal. The bot therefore trades rarely,
concentrated, and drawdown-first. The final window is recorded after
entries close, so every decision is causal — only candles already
received are used; there is no lookahead and no practice-window replay.
No trade is scheduled by step or by price level taken from the practice
window; every entry and exit is computed from the candles seen so far.

## What v3 changed vs v1 (2026-12-08)

v1's entry filters rejected the whole practice rally: its breakout RSI
band capped at 72 while the rally ran at RSI 70–93, its z-score cap of
1.8 while the rally ran at z 1.5–4, and its vol-percentile gate sat at
0.96–1.00 through the rally (realised vol spikes mechanically at the
start of any strong directional move). Its trend-break exit also flipped
a winning leg on two candles of chop noise. v3 fixes those flaws and
adds crash protection:

- Breakout leg: RSI band widened to [50, 95], z-score cap raised to 5,
  slow-EMA slope threshold lowered to 1.001, vol-percentile gate removed.
- Regime filter on both legs: ROC(48) > 0 — no new longs while the
  asset's medium-term trend is down.
- Exits: trailing stop 5% from the leg peak (whether or not the leg is
  in profit), trend-break exit confirmed over 2 candles (dip legs get a
  3-candle grace), a portfolio stop that liquidates a leg at 3% total
  equity drawdown. No single-candle shock exit, no timed exit, no
  take-profit — winners are held unless a protective exit fires.
- Sizing: base 35% of holdings (inverse-ATR), up to 60% per asset and
  100% deployed; 2-candle cooldown after a trade.

## Market model kept by the bot

The bot mirrors the harness ledger exactly in integer pBTC: total
holdings E = BTC balance + positions at latest close; a buy/sell of N%
means floor(E × N / 100) of value; orders fill at the asset's next candle
open with a 0.3% fee (rejected on a gap or on the last step). Keeping this
mirror means every emitted order is one the harness will accept.

## Entries (per asset, on that asset's candle line)

At most 3 concurrent legs (the traded universe is ETH, SOL, RAY vs BTC).
Two causal legs, both behind a fee-aware hurdle (plausible move must
clear 2× the round-trip fee) and the ROC(48) regime filter:

- **Dip leg:** drawdown ≥2% from the 24-candle high, z-score ≤ −1,
  RSI ≤ 45, two consecutive green closes (confirmed reversal), a
  non-collapsing trend gate, and either a strong regime or true
  capitulation (dip ≥6% and RSI ≤30).
- **Breakout leg:** Donchian-20 breakout, ROC(12) > 0, RSI in [50, 95],
  fast EMA above slow EMA with a rising slow-EMA slope, z-score ≤ 5,
  and breadth ≥40% of known assets in uptrend.

Sizing is inverse-ATR around 35% of holdings, clamped to [20%, 60%] per
asset and ≤100% deployed overall. A 2-candle cooldown follows any trade
on the asset; a losing exit blocks re-entry for 6 candles.

## Exits

−6% hard stop, −5% trailing stop from the leg peak, trend-break exit
confirmed over 2 candles (3-candle grace for dip legs), a portfolio
stop at 3% total equity drawdown, and a dust close for residual
positions under 5% of holdings. Positions still open at the end are
closed by the harness itself at the latest close.

## Drawdown governor

On peak holdings: past 4% drawdown new sizes halve, past 7% entries are
blocked, past 10% open legs are liquidated to BTC and entries halt.

## Eligibility fallback

An entry needs at least one filled trade to take a prize. If no trade
has filled by an asset's 200th candle and the asset is in a mild uptrend
(close above slow EMA), the bot takes one minimum-size (20%) leg; the
normal exit rules then apply.

## Validation (2026-12-08, build session)

Exact-ledger replay on the kit practice window (Dec 1–4, 288 steps;
the replay reproduces the server dev score for v1 exactly, so it is
trusted for v3): v3 scores 1044278605656 pBTC (final 1064981715416,
worst drawdown 19439 ppm, 9 filled trades) vs v1's 998010344772
(final 1010000401843, drawdown 11871 ppm, 4 trades). Stress probes on
synthetic mirrors of the same window: mirrored downtrend 0.940
(v1: 0.975), rally-then-crash 0.976 (v1: 0.995). v3 trades some crash
protection for rally capture; the final window (Dec 11–14) is unseen,
so no number above is a promise about it.

## Determinism

Pure Python stdlib, no randomness, no wall clock, no network. The same
candle lines always produce the same decision lines, so the harness's
two executions agree byte for byte.
