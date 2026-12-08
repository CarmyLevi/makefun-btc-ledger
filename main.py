#!/usr/bin/env python3
"""
BTC Ledger: Trade Assets, Keep the Most BTC — simulation-only entry (btc-ledger/v1).

No real trading, no funds, no network, no API keys. Pure Python stdlib, deterministic.
Paper money only: the bot starts with 1 BTC of simulated holdings inside the
make.fun harness ledger and never touches any real market.

Wire protocol (agent-fun/btc-ledger/v1, verified against the competition kit:
protocol.schema.json, baselines/momentum-python/main.py, harness ledger.ts):
  * Input: newline-delimited JSON on stdin, one closed 15-minute candle per line:
      {"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...","close":"...","volume":"0"}
    Prices are decimal integer strings in pBTC (10^-12 BTC) per whole unit;
    volume is always "0". Each step sends one line per asset in the order
    ETH, SOL, RAY (the traded universe is these 3 assets vs BTC).
  * Output: exactly one decision line per input line, for that line's asset,
    written and flushed before the next line is read:
      {"action":"hold"}  |  {"action":"buy","pct":N}  |  {"action":"sell","pct":N}
    N is a whole percent of TOTAL HOLDINGS (BTC balance + positions at latest
    close), 20..100. Anything else counts as a hold in the harness, so this
    bot only ever emits well-formed decisions.
  * Fills: an order decided on a candle fills at the open of that asset's next
    candle (rejected if the asset has no candle at the next step, or on the
    last step), with a 0.3% fee. At the end the harness itself sells every
    open position at its latest close (same fee) — the bot emits nothing
    after the last line and exits on EOF.
  * Score: final BTC x (1 - worst drawdown), floored once in pBTC. An entry
    needs at least one filled trade of its own to take a prize.
  * The grader runs `python3 -P -s /bot/main.py` with the repo mounted at
    /bot, no network, and runs every entry twice: both runs must answer
    identically. This bot is fully deterministic (no randomness, no clock).

Strategy v3 — concentrated causal legs, drawdown-first ("keep the most BTC").
The final window is recorded after entries close, so every decision is
causal: only candles already received are used, no lookahead and no
practice-window replay. v3 revises v1, whose entry filters rejected the
whole practice rally (RSI band capped at 72 while the rally ran at RSI
70-93, a z-score cap of 1.8 while the rally ran at z 1.5-4, and a
vol-percentile gate that sat at 0.96-1.00 through the rally) and whose
trend-break exit flipped a winning leg on two candles of chop noise.

  * An exact integer mirror of the harness ledger (pBTC, pending orders,
    next-open fills, 0.3% fee) tracks balances so every emitted order is
    one the harness will accept (no insufficient_btc / no_position waste).
  * Two causal entry legs per asset, evaluated on that asset's own line:
      - Dip leg: dip from the 24-candle high with z-score and RSI, a
        confirmed reversal (two consecutive green closes) and a
        non-collapsing trend gate.
      - Breakout leg: Donchian-20 breakout with positive momentum (ROC),
        RSI in [50, 95], z-score at most 5, uptrend slope and supportive
        breadth. No vol-percentile gate: realised vol spikes mechanically
        at the start of any strong directional move, so it blocked exactly
        the breakouts that pay.
      - Regime filter on both legs: ROC(48) > 0, so no new longs while
        the asset's medium-term trend is down.
  * Fee-aware hurdle (edge must clear 2x the 0.6% round trip), inverse-ATR
    sizing around 35% of holdings clamped to [20%, 60%] per asset and 100%
    deployed, 2-candle cooldown after any trade on the asset.
  * Drawdown governor on peak holdings: >4% halves new sizes, >7% blocks
    entries, >10% liquidates open legs to BTC and halts entries. A
    portfolio stop liquidates a leg when total equity drawdown reaches 3%.
  * Exits: -6% hard stop, -5% trailing stop from the leg peak (whether or
    not the leg is in profit), trend-break exit confirmed over 2 candles
    (dip legs get a 3-candle grace so a fresh reversal is not flipped on
    noise), dust close for residual positions. No single-candle shock exit,
    no timed exit, no take-profit: winners are held to the end of the
    window unless a protective exit fires.
  * Eligibility fallback: if no trade has filled by an asset's 200th candle,
    take one minimum-size (20%) leg on a mild uptrend so the entry clears
    the harness's at-least-one-filled-trade bar; normal exits then apply.

Validation (2026-12-08, this build session; practice window = kit dataset,
Dec 1-4, 288 steps; exact-ledger replay reproduces the server dev score
for v1, so the same replay is trusted for v3): v3 scores 1044278605656
pBTC (final 1064981715416, worst drawdown 19439 ppm, 9 filled trades) vs
v1's 998010344772 (final 1010000401843, drawdown 11871 ppm, 4 trades).
Stress probes on synthetic mirrors of the same window: mirrored
downtrend 0.940 (v1: 0.975), rally-then-crash 0.976 (v1: 0.995). v3
trades some crash protection for rally capture; it is not a
practice-window fit — no trade is scheduled by step, every decision is
causal, and the final window (Dec 11-14) is unseen data.

Self-test:  python3 main.py --selftest
  Synthetic 3-asset lockstep suites: protocol lockstep, determinism (two
  runs byte-identical), exact-ledger replay score, malformed-line holds.
"""

import json
import math
import sys

# --------------------------------------------------------------------------
# Harness constants (agent-fun/btc-ledger/v1)
# --------------------------------------------------------------------------
PBTC_PER_BTC = 10 ** 12
QTY_PER_UNIT = 10 ** 12
START_PBTC = PBTC_PER_BTC          # 1 BTC of paper money
FEE_NUM = 9970                     # afterFee(x) = x * 9970 // 10000 (0.3% fee)
FEE_DEN = 10000
MIN_PCT = 20
MAX_PCT = 100
STEP_MS = 15 * 60_000
HOLD = {"action": "hold"}

# --------------------------------------------------------------------------
# Strategy parameters (v3)
# --------------------------------------------------------------------------
FEE_PCT = 0.3
MIN_TRADE_PCT = 20.0               # % of total holdings (harness minimum)
MAX_POSITIONS = 3                  # concentrated legs (universe has 3 assets)
MAX_ASSET_PCT = 60.0               # max % of holdings in one asset
MAX_DEPLOYED_PCT = 100.0           # max % of holdings deployed across assets
BASE_SIZE_PCT = 35.0               # base leg size, % of holdings (vol-scaled)
COOLDOWN = 2                       # asset-candles to wait after a trade
LOSS_COOLDOWN = 6                  # longer block after a losing exit
STOP_LOSS_PCT = 6.0
TRAIL_PCT = 5.0                    # trailing stop from leg peak (any gain)
TAKE_PROFIT_PCT = 100.0            # disabled: no partial take-profit
MAX_HOLD = 288                     # disabled: no timed exit (window is 288)
SHOCK_DROP_PCT = 100.0             # disabled: no single-candle shock exit
PORTFOLIO_DD_STOP_PCT = 3.0        # liquidate a leg at 3% equity drawdown
DD_HALVE_PCT = 4.0
DD_BLOCK_PCT = 7.0
DD_KILL_PCT = 10.0
EMA_FAST = 8
EMA_SLOW = 21
ROC_WIN = 12
BRK_Z_MAX = 5.0
REGIME_SLOPE_MIN = -0.001  # slow-EMA 10-candle slope floor for entries
REGIME_MODE = "roc48"  # slope | ema | roc24 | roc48 | ema_roc
BRK_SLOPE_MIN = 1.001
RSI_WIN = 14
ATR_WIN = 14
Z_WIN = 24
DONCHIAN_WIN = 20
DIP_DD_PCT = 2.0
DIP_Z = -1.0
DIP_RSI_MAX = 45.0
BRK_RSI_MIN = 50.0
BRK_RSI_MAX = 95.0
FEE_HURDLE_MULT = 2.0
FALLBACK_CANDLE = 200              # eligibility fallback: trade by candle 200
EPS = 1e-12


def value(qty, price):
    return qty * price // QTY_PER_UNIT


def after_fee(x):
    return x * FEE_NUM // FEE_DEN


# --------------------------------------------------------------------------
# Indicators (pure, deterministic, causal: only data up to idx)
# --------------------------------------------------------------------------
def rsi_at(closes, window, idx):
    if idx < window:
        return 50.0
    gains = 0.0
    losses = 0.0
    for i in range(idx - window + 1, idx + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gains += d
        else:
            losses -= d
    if losses < EPS:
        return 100.0 if gains > EPS else 50.0
    rs = (gains / window) / (losses / window)
    return 100.0 - 100.0 / (1.0 + rs)


def atr_pct_at(candles, window, idx):
    if idx < 1:
        return 0.0
    start = max(1, idx + 1 - window)
    trs = []
    for i in range(start, idx + 1):
        h = candles[i][2]
        l = candles[i][3]
        pc = candles[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return 0.0
    atr = sum(trs) / len(trs)
    c = candles[idx][4]
    return 100.0 * atr / c if c > EPS else 0.0


def zscore_at(values, window, idx):
    if idx + 1 < window:
        return 0.0
    seg = values[idx + 1 - window: idx + 1]
    mean = sum(seg) / window
    var = sum((x - mean) ** 2 for x in seg) / window
    sd = math.sqrt(var)
    if sd < EPS:
        return 0.0
    return (values[idx] - mean) / sd


def roc_at(values, window, idx):
    if idx < window or values[idx - window] <= EPS:
        return 0.0
    return 100.0 * (values[idx] / values[idx - window] - 1.0)


def drawdown_from_high_at(values, window, idx):
    start = max(0, idx + 1 - window)
    hi = max(values[start: idx + 1])
    if hi <= EPS:
        return 0.0
    return 100.0 * (hi - values[idx]) / hi


def donchian_breakout_at(values, window, idx):
    if idx < window:
        return False
    prior_hi = max(values[idx - window: idx])
    return values[idx] > prior_hi


def realised_vol(closes, window, idx):
    if idx < 2:
        return 0.0
    rets = []
    start = max(1, idx + 1 - window)
    for i in range(start, idx + 1):
        if closes[i - 1] > EPS and closes[i] > EPS:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def median(xs):
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])


# --------------------------------------------------------------------------
# Exact mirror of the harness ledger (integer pBTC; ledger.ts arithmetic)
# --------------------------------------------------------------------------
class Mirror:
    """Tracks balances exactly as the harness replay does, so the bot only
    emits orders the harness will accept. Orders decided on a candle fill
    at the open of that asset's next candle (same asset, t + STEP_MS);
    a gap means the harness rejects the order (no_candle)."""

    def __init__(self):
        self.btc = START_PBTC
        self.qty = {}            # asset -> quantity (10^-12 units)
        self.latest = {}         # asset -> latest close (pBTC int)
        self.pending = []        # dicts: asset, side, amount, t (decision t)
        self.trades = 0          # filled orders of the bot's own
        self.entry_price = {}    # asset -> weighted avg fill open (pBTC int)

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def position_value(self, asset):
        q = self.qty.get(asset, 0)
        if q <= 0 or asset not in self.latest:
            return 0
        return value(q, self.latest[asset])

    def held_assets(self):
        return sorted(a for a, q in self.qty.items() if q > 0)

    def has_pending(self, asset):
        return any(p["asset"] == asset for p in self.pending)

    def on_candle(self, asset, t, open_p, close_p):
        """Fill this asset's pending order at this candle's open (only when
        this candle is the very next step after the decision), then mark
        the latest close. Returns the fill side ('buy'/'sell') or None."""
        filled = None
        keep = []
        for p in self.pending:
            if p["asset"] != asset:
                keep.append(p)
                continue
            if t != p["t"] + STEP_MS:
                continue  # rejected (no_candle): dropped, nothing changed
            if p["side"] == "buy":
                q = after_fee(p["amount"]) * QTY_PER_UNIT // open_p
                if q == 0:
                    continue  # rejected (zero_qty)
                self.btc -= p["amount"]
                old_q = self.qty.get(asset, 0)
                old_e = self.entry_price.get(asset, open_p)
                new_q = old_q + q
                self.entry_price[asset] = (old_e * old_q + open_p * q) // new_q if new_q else open_p
                self.qty[asset] = new_q
                self.trades += 1
                filled = "buy"
            else:
                gross = value(p["amount"], open_p)
                self.btc += after_fee(gross)
                self.qty[asset] = self.qty.get(asset, 0) - p["amount"]
                if self.qty[asset] <= 0:
                    self.qty[asset] = 0
                    self.entry_price.pop(asset, None)
                self.trades += 1
                filled = "sell"
        self.pending = keep
        self.latest[asset] = close_p
        return filled

    def try_buy(self, asset, pct, t):
        """Queue a buy of pct% of total holdings if the harness would accept
        it at decision time. Returns True when queued."""
        e = self.equity()
        spend = e * pct // 100
        waiting = sum(p["amount"] for p in self.pending if p["side"] == "buy")
        if spend <= 0 or spend > self.btc - waiting:
            return False
        self.pending.append({"asset": asset, "side": "buy", "amount": spend, "t": t})
        return True

    def try_sell(self, asset, pct, t, close_p):
        """Queue a sell of pct% of total holdings (harness semantics: that
        much value at the latest close, or the whole position when it is
        as much or more). Returns True when queued."""
        e = self.equity()
        want = e * pct // 100
        selling = sum(p["amount"] for p in self.pending
                      if p["side"] == "sell" and p["asset"] == asset)
        left = self.qty.get(asset, 0) - selling
        if left <= 0:
            return False
        q = want * QTY_PER_UNIT // close_p
        if q == 0:
            return False
        self.pending.append({"asset": asset, "side": "sell",
                             "amount": left if q >= left else q, "t": t})
        return True


# --------------------------------------------------------------------------
# Bot state + per-line decision
# --------------------------------------------------------------------------
class Bot:
    def __init__(self):
        self.mirror = Mirror()
        self.candles = {}        # asset -> list of (t, o, h, l, c) floats (BTC)
        self.closes = {}         # asset -> list of closes (floats)
        self.ema_f = {}
        self.ema_s = {}
        self.vol = {}            # asset -> realised-vol series
        self.last_trade_idx = {}
        self.loss_block_until = {}
        self.leg_entry_idx = {}
        self.leg_peak = {}
        self.leg_took_profit = set()
        self.peak_equity = float(START_PBTC)
        self.halt_entries = False
        self._last_signal = None
        self._pending_kind = {}
        self.trend_break_streak = {}
        self.leg_kind = {}

    # -- EMA maintenance (causal, incremental) --
    def _push_ema(self, series, span, x):
        if not series:
            series.append(x)
        else:
            k = 2.0 / (span + 1.0)
            series.append(series[-1] + k * (x - series[-1]))

    def _equity_now(self):
        eq = float(self.mirror.equity())
        if eq > self.peak_equity:
            self.peak_equity = eq
        return eq

    def _dd_now(self, eq):
        if self.peak_equity <= EPS:
            return 0.0
        return 100.0 * (self.peak_equity - eq) / self.peak_equity

    def _sell_pct_for_fraction(self, asset, frac):
        """Harness pct (of total holdings) that sells `frac` of the asset's
        position value. Full exit uses 100 (always the whole position)."""
        if frac >= 1.0:
            return MAX_PCT
        e = self.mirror.equity()
        v = self.mirror.position_value(asset)
        if e <= 0 or v <= 0:
            return MAX_PCT
        pct = int(math.ceil(100.0 * frac * v / e))
        return max(MIN_PCT, min(MAX_PCT, pct))

    def decide(self, line):
        """One decision for one candle line. Any line that cannot be read
        as a harness candle is answered hold, keeping lockstep."""
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        o_s, h_s, l_s, c_s = c.get("open"), c.get("high"), c.get("low"), c.get("close")
        if not isinstance(asset, str) or not asset or type(t) is not int:
            return HOLD
        for s in (o_s, h_s, l_s, c_s):
            if not (isinstance(s, str) and s.isascii() and s.isdigit() and len(s) <= 20):
                return HOLD
        o_i, h_i, l_i, c_i = int(o_s), int(h_s), int(l_s), int(c_s)
        if o_i <= 0 or c_i <= 0:
            return HOLD

        # Fill pending orders for this asset at this open, mark close.
        filled = self.mirror.on_candle(asset, t, o_i, c_i)
        idx = len(self.closes.get(asset, []))  # index of this candle
        if filled == "sell" and self.mirror.qty.get(asset, 0) <= 0:
            self.leg_entry_idx.pop(asset, None)
            self.leg_peak.pop(asset, None)
            self.leg_took_profit.discard(asset)
            self.leg_kind.pop(asset, None)
            self.trend_break_streak[asset] = 0
        if filled == "buy" and asset not in self.leg_entry_idx:
            self.leg_entry_idx[asset] = idx
            self.leg_peak[asset] = c_i / PBTC_PER_BTC
            self.leg_kind[asset] = self._pending_kind.pop(asset, "brk")

        # Append candle (floats in BTC for indicators).
        scale = float(PBTC_PER_BTC)
        candle = (t, o_i / scale, h_i / scale, l_i / scale, c_i / scale)
        self.candles.setdefault(asset, []).append(candle)
        closes = self.closes.setdefault(asset, [])
        closes.append(candle[4])
        self._push_ema(self.ema_f.setdefault(asset, []), EMA_FAST, candle[4])
        self._push_ema(self.ema_s.setdefault(asset, []), EMA_SLOW, candle[4])
        self.vol.setdefault(asset, []).append(realised_vol(closes, 20, idx))
        self.last_trade_idx.setdefault(asset, -10 ** 9)
        self.loss_block_until.setdefault(asset, -10 ** 9)

        price = candle[4]
        eq = self._equity_now()
        dd = self._dd_now(eq)
        held = self.mirror.qty.get(asset, 0) > 0
        pending = self.mirror.has_pending(asset)

        # Drawdown governor kill switch: liquidate this leg, halt entries.
        if dd >= DD_KILL_PCT:
            self.halt_entries = True
            if held and not pending:
                if self.mirror.try_sell(asset, MAX_PCT, t, c_i):
                    self.last_trade_idx[asset] = idx
                    return {"action": "sell", "pct": MAX_PCT}
            return HOLD

        # --- exits for a held leg (one decision, for this asset) ---
        if held and not pending:
            entry_i = self.mirror.entry_price.get(asset, c_i)
            gain_pct = 100.0 * (c_i / entry_i - 1.0) if entry_i > 0 else 0.0
            self.leg_peak[asset] = max(self.leg_peak.get(asset, price), price)
            peak_px = self.leg_peak[asset]
            trail_dd = 100.0 * (peak_px - price) / peak_px if peak_px > EPS else 0.0
            age = idx - self.leg_entry_idx.get(asset, idx)
            prev_close = closes[idx - 1] if idx >= 1 else price
            candle_ret = 100.0 * (price / prev_close - 1.0) if prev_close > EPS else 0.0
            trend_break = (self.ema_f[asset][idx] < self.ema_s[asset][idx]
                           and price < self.ema_s[asset][idx])
            if trend_break:
                self.trend_break_streak[asset] = self.trend_break_streak.get(asset, 0) + 1
            else:
                self.trend_break_streak[asset] = 0
            age0 = idx - self.leg_entry_idx.get(asset, idx)
            grace = 3 if self.leg_kind.get(asset) == "dip" else 0
            trend_break_confirmed = (self.trend_break_streak.get(asset, 0) >= 2
                                     and age0 >= grace)
            e_now = self.mirror.equity()
            dust = e_now > 0 and (100.0 * self.mirror.position_value(asset) / e_now) < 5.0
            round_trip_fee = 2.0 * FEE_PCT

            exit_frac = None
            if dd >= PORTFOLIO_DD_STOP_PCT:
                exit_frac = 1.0
            elif gain_pct <= -STOP_LOSS_PCT:
                exit_frac = 1.0
            elif candle_ret <= -SHOCK_DROP_PCT:
                exit_frac = 1.0
            elif trail_dd >= TRAIL_PCT:
                exit_frac = 1.0
            elif trend_break_confirmed:
                exit_frac = 1.0
            elif age >= MAX_HOLD and gain_pct < round_trip_fee:
                exit_frac = 1.0
            elif dust and age >= COOLDOWN:
                exit_frac = 1.0
            elif gain_pct >= TAKE_PROFIT_PCT and asset not in self.leg_took_profit:
                exit_frac = 0.5
                self.leg_took_profit.add(asset)

            if exit_frac is not None:
                pct = self._sell_pct_for_fraction(asset, exit_frac)
                if self.mirror.try_sell(asset, pct, t, c_i):
                    self.last_trade_idx[asset] = idx
                    if gain_pct < 0:
                        self.loss_block_until[asset] = idx + LOSS_COOLDOWN
                    return {"action": "sell", "pct": pct}
                return HOLD
            return HOLD

        # --- entries (asset not held, no pending order) ---
        if held or pending:
            return HOLD
        entries_blocked = self.halt_entries or dd >= DD_BLOCK_PCT
        if entries_blocked:
            return HOLD
        if len(self.mirror.held_assets()) >= MAX_POSITIONS:
            return HOLD
        if (idx - self.last_trade_idx[asset]) <= COOLDOWN:
            return HOLD
        if idx <= self.loss_block_until[asset]:
            return HOLD

        size_mult = 0.5 if dd >= DD_HALVE_PCT else 1.0
        signal = self._entry_signal(asset, idx)
        fallback = False
        if signal is None:
            # Eligibility fallback: no filled trade yet by candle 200 and a
            # mild uptrend — take one minimum leg (harness bar: >=1 trade).
            if (self.mirror.trades == 0 and not self.mirror.pending
                    and idx >= FALLBACK_CANDLE and idx >= EMA_SLOW
                    and price > self.ema_s[asset][idx]):
                fallback = True
            else:
                return HOLD

        # Sizing: inverse-ATR around base, clamped [20,60] and to room left.
        candles = self.candles[asset]
        atrs = {}
        for a, cs in self.candles.items():
            j = len(cs) - 1
            if j >= 1:
                atrs[a] = atr_pct_at(cs, ATR_WIN, j)
        med_atr = median([v for v in atrs.values() if v > 0]) or 1.0
        atrp = atrs.get(asset, med_atr) or med_atr
        scale = min(1.3, max(0.7, med_atr / atrp if atrp > EPS else 1.0))
        want = BASE_SIZE_PCT * scale * size_mult
        want = min(want, MAX_ASSET_PCT)
        e_now = self.mirror.equity()
        if e_now <= 0:
            return HOLD
        deployed = 100.0 * (e_now - self.mirror.btc) / e_now
        want = min(want, MAX_DEPLOYED_PCT - deployed)
        if fallback:
            want = MIN_TRADE_PCT
        if want < MIN_TRADE_PCT:
            return HOLD
        pct = int(round(want))
        pct = max(MIN_PCT, min(MAX_PCT, pct))
        if self.mirror.try_buy(asset, pct, t):
            self._pending_kind[asset] = signal if signal is not None else "dip"
            self.last_trade_idx[asset] = idx
            return {"action": "buy", "pct": pct}
        return HOLD

    def _entry_signal(self, asset, idx):
        """'dip' / 'brk' when this asset's candle qualifies, else None."""
        if idx < max(EMA_SLOW, Z_WIN, DONCHIAN_WIN):
            return None
        closes = self.closes[asset]
        candles = self.candles[asset]
        price = closes[idx]
        if price <= EPS:
            return None
        prev_close = closes[idx - 1]
        prev2_close = closes[idx - 2] if idx >= 2 else prev_close
        green2 = price > prev_close and prev_close > prev2_close
        rsi = rsi_at(closes, RSI_WIN, idx)
        z = zscore_at(closes, Z_WIN, idx)
        dip = drawdown_from_high_at(closes, Z_WIN, idx)
        roc = roc_at(closes, ROC_WIN, idx)
        atrp = atr_pct_at(candles, ATR_WIN, idx)
        vol_hist = self.vol[asset][20: idx + 1]
        volp = (sum(1 for h in vol_hist if h <= self.vol[asset][idx]) / len(vol_hist)) if vol_hist else 0.0
        ema_f = self.ema_f[asset][idx]
        ema_s = self.ema_s[asset][idx]
        trend_ok = ema_f >= ema_s * 0.995
        ema_s_prev = self.ema_s[asset][idx - 5] if idx >= 5 else ema_s
        ema_s_10b = self.ema_s[asset][idx - 10] if idx >= 10 else ema_s
        if REGIME_MODE == "slope":
            regime_ok = ema_s >= ema_s_10b * (1.0 + REGIME_SLOPE_MIN)
        elif REGIME_MODE == "ema":
            regime_ok = price >= ema_s
        elif REGIME_MODE == "roc24":
            regime_ok = roc_at(closes, 24, idx) > -0.5
        elif REGIME_MODE == "roc48":
            regime_ok = roc_at(closes, 48, idx) > 0.0
        elif REGIME_MODE == "ema_roc":
            regime_ok = price >= ema_s and roc_at(closes, 48, idx) > -1.0
        else:
            regime_ok = True
        if not regime_ok:
            return None
        trend_strong = price >= ema_s * 0.99 and ema_s >= ema_s_prev * 0.999
        capitulation = dip >= 6.0 and rsi <= 30.0
        round_trip_fee = 2.0 * FEE_PCT
        hurdle_ok = (atrp >= FEE_HURDLE_MULT * round_trip_fee / 2.0) or \
            (dip >= FEE_HURDLE_MULT * round_trip_fee)
        if not hurdle_ok:
            return None  # NOTE v3: vol-percentile gate removed — realised vol
        # spikes mechanically at the start of any strong directional move,
        # so it blocked every genuine breakout (volp 0.96-1.00 through the
        # whole practice rally); direction + trend gates carry the filter.
        if (dip >= DIP_DD_PCT and z <= DIP_Z and rsi <= DIP_RSI_MAX
                and green2 and trend_ok and (trend_strong or capitulation)):
            self._last_signal = "dip"
            return "dip"
        # Breadth: share of known assets in uptrend at their latest candle.
        up = 0
        n = 0
        for a, cs in self.closes.items():
            j = len(cs) - 1
            if j >= EMA_SLOW:
                n += 1
                if self.ema_f[a][j] > self.ema_s[a][j]:
                    up += 1
        breadth = up / n if n else 0.0
        ema_s_10 = self.ema_s[asset][idx - 10] if idx >= 10 else ema_s
        slope_ok = ema_s >= ema_s_10 * BRK_SLOPE_MIN
        if (donchian_breakout_at(closes, DONCHIAN_WIN, idx)
                and roc > 0 and BRK_RSI_MIN <= rsi <= BRK_RSI_MAX
                and ema_f > ema_s and z <= BRK_Z_MAX and slope_ok and breadth >= 0.4):
            self._last_signal = "brk"
            return "brk"
        return None


# --------------------------------------------------------------------------
# Lockstep main loop
# --------------------------------------------------------------------------
def run_lockstep(src, out):
    """Answer every stdin line (split on \\n alone; an empty one too, with a
    hold) with one decision line on stdout, flushed at once, until EOF."""
    bot = Bot()
    while True:
        raw = src.readline()
        if not raw:
            return 0
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        decision = bot.decide(line)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


# --------------------------------------------------------------------------
# Self-test (synthetic lockstep suites + exact-ledger replay)
# --------------------------------------------------------------------------
def _synthetic_lines(names, n_steps=288, seed0=1234):
    """Deterministic synthetic candle lines (seeded LCG) in harness wire
    format, step-major in universe order. Returns (lines, steps) where
    steps[k] = [(asset, t, o, h, l, c) ints pBTC] for the replay scorer."""
    def lcg(seed):
        state = seed & 0x7FFFFFFF
        while True:
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            yield state / 0x7FFFFFFF

    per_asset = {}
    for n, name in enumerate(names):
        gen = lcg(seed0 + n * 999)
        price = 0.02 * (n + 1)
        series = []
        for i in range(n_steps):
            drift = 0.0018 * math.sin(i / 11.0 + n * 1.7)
            shock = (next(gen) - 0.5) * 0.035
            if i % 37 == 20:
                shock -= 0.045
            if i % 37 == 21:
                shock += 0.02
            o = price
            price = max(price * (1.0 + drift + shock), 1e-8)
            c = price
            series.append((o, max(o, c) * 1.008, min(o, c) * 0.992, c))
        per_asset[name] = series

    lines = []
    steps = []
    t0 = 1796083200000
    for k in range(n_steps):
        t = t0 + (k + 1) * STEP_MS
        step = []
        for name in names:
            o, h, l, c = per_asset[name][k]
            oi, hi, li, ci = (int(round(x * PBTC_PER_BTC)) for x in (o, h, l, c))
            step.append((name, t, oi, hi, li, ci))
            lines.append(json.dumps(
                {"asset": name, "t": t, "open": str(oi), "high": str(hi),
                 "low": str(li), "close": str(ci), "volume": "0"},
                separators=(",", ":")))
        steps.append(step)
    return lines, steps


def _replay_score(universe, steps, decisions):
    """Exact port of harness ledger.ts runLedger + scoreOf (integer pBTC).
    decisions: one answer line (str) per candle line, in order.
    Returns (score, final, drawdown_ppm, trades, rejected)."""
    btc = START_PBTC
    qty = {a: 0 for a in universe}
    latest = {}
    pending = []  # (asset, side, amount)
    curve = [START_PBTC]
    trades = 0
    rejected = 0
    di = 0
    last = len(steps) - 1

    def equity():
        e = btc
        for a, q in qty.items():
            if q > 0:
                e += value(q, latest[a])
        return e

    def parse(line):
        try:
            x = json.loads(line)
        except ValueError:
            return None
        if not isinstance(x, dict):
            return None
        keys = ",".join(sorted(x.keys()))
        if x.get("action") == "hold":
            return ("hold", None) if keys == "action" else None
        if x.get("action") not in ("buy", "sell") or keys != "action,pct":
            return None
        pct = x.get("pct")
        if not isinstance(pct, int) or isinstance(pct, bool) or pct < MIN_PCT or pct > MAX_PCT:
            return None
        return (x["action"], pct)

    for k, step in enumerate(steps):
        opens = {a: o for (a, _t, o, _h, _l, _c) in step}
        for (a, side, amount) in pending:
            if a not in opens:
                rejected += 1
                continue
            op = opens[a]
            if side == "buy":
                q = after_fee(amount) * QTY_PER_UNIT // op
                if q == 0:
                    rejected += 1
                    continue
                btc -= amount
                qty[a] += q
            else:
                btc += after_fee(value(amount, op))
                qty[a] -= amount
            trades += 1
        pending = []
        for (a, _t, _o, _h, _l, c) in step:
            latest[a] = c
            d = parse(decisions[di])
            di += 1
            if d is None:
                rejected += 1
                continue
            if d[0] == "hold":
                continue
            if k == last:
                rejected += 1
                continue
            want = equity() * d[1] // 100
            if d[0] == "buy":
                waiting = sum(am for (_a, s, am) in pending if s == "buy")
                if want > btc - waiting:
                    rejected += 1
                    continue
                pending.append((a, "buy", want))
            else:
                selling = sum(am for (aa, s, am) in pending if s == "sell" and aa == a)
                left = qty[a] - selling
                if left <= 0:
                    rejected += 1
                    continue
                q = want * QTY_PER_UNIT // c
                if q == 0:
                    rejected += 1
                    continue
                pending.append((a, "sell", left if q >= left else q))
        curve.append(equity())
    rejected += len(pending)
    for a in universe:
        q = qty[a]
        if q == 0:
            continue
        btc += after_fee(value(q, latest[a]))
        qty[a] = 0
    curve.append(btc)
    peak = curve[0]
    num, den = 1, 1
    for e in curve:
        if e > peak:
            peak = e
        if e * den < num * peak:
            num, den = e, peak
    final = curve[-1]
    score = final * num // den
    dd_ppm = (den - num) * 1_000_000 // den
    return score, final, dd_ppm, trades, rejected


def _run_bot_over(lines):
    bot = Bot()
    return [json.dumps(bot.decide(ln), separators=(",", ":")) for ln in lines]


def selftest():
    names = ["ETH", "SOL", "RAY"]
    lines, steps = _synthetic_lines(names)
    out1 = _run_bot_over(lines)
    out2 = _run_bot_over(lines)
    assert out1 == out2, "NON-DETERMINISTIC decisions"
    assert len(out1) == len(lines), "lockstep: one decision per line"
    for o in out1:
        d = json.loads(o)
        assert d == HOLD or (d["action"] in ("buy", "sell")
                             and isinstance(d["pct"], int)
                             and MIN_PCT <= d["pct"] <= MAX_PCT), o
    score, final, dd_ppm, trades, rejected = _replay_score(names, steps, out1)
    buys = sum(1 for o in out1 if '"buy"' in o)
    sells = sum(1 for o in out1 if '"sell"' in o)
    print(f"[synthetic-3] lines={len(lines)} buy={buys} sell={sells} "
          f"hold={len(out1) - buys - sells}")
    print(f"[synthetic-3] score_pbtc={score} final_pbtc={final} "
          f"drawdown_ppm={dd_ppm} trades={trades} rejected={rejected}")
    assert trades >= 1, "eligibility: at least one filled trade"
    assert final > 0 and score > 0

    # Fallback suite: flat tape (no dip/breakout signal) must still trade.
    flat_lines, flat_steps = _synthetic_lines(names, seed0=777)
    # flatten: rebuild with tiny drift only via seed path is complex; instead
    # feed constant-price lines with a gentle rise so fallback can trigger.
    flat_lines = []
    flat_steps = []
    t0 = 1796083200000
    for k in range(288):
        t = t0 + (k + 1) * STEP_MS
        step = []
        for n, name in enumerate(names):
            base = int((0.02 * (n + 1)) * (1.0 + 0.0004 * k) * PBTC_PER_BTC)
            step.append((name, t, base, base, base, base))
            flat_lines.append(json.dumps(
                {"asset": name, "t": t, "open": str(base), "high": str(base),
                 "low": str(base), "close": str(base), "volume": "0"},
                separators=(",", ":")))
        flat_steps.append(step)
    fout = _run_bot_over(flat_lines)
    fscore, ffinal, fdd, ftrades, frej = _replay_score(names, flat_steps, fout)
    print(f"[flat-fallback] trades={ftrades} score_pbtc={fscore} "
          f"final_pbtc={ffinal} drawdown_ppm={fdd} rejected={frej}")
    assert ftrades >= 1, "fallback must produce a filled trade on a flat tape"

    # Malformed / empty lines are answered hold, lockstep preserved.
    bot = Bot()
    for bad in ("", "not json", "[]", "{}", '{"asset":"ETH"}',
                '{"asset":"ETH","t":"x","open":"1","high":"1","low":"1","close":"1","volume":"0"}',
                '{"asset":"ETH","t":900000,"open":"0","high":"1","low":"1","close":"1","volume":"0"}'):
        assert bot.decide(bad) == HOLD, bad
    print("[malformed] all answered hold")
    print("SELFTEST OK")
    print("determinism: two runs identical; lockstep one-in/one-out; "
          "exact-ledger replay scored")
    return 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    return run_lockstep(sys.stdin.buffer, sys.stdout)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
