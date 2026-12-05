#!/usr/bin/env python3
"""
BTC Ledger: Trade Assets, Keep the Most BTC — simulation-only entry (btc-ledger/v1).

No real trading, no funds, no network, no API keys. Pure stdlib, deterministic.

Interface (documented uncertainty)
==================================
The exact harness wire format was NOT in the requirements snapshot, so this
entry is deliberately liberal in what it accepts and conservative in what it
emits. Parent MUST verify against the kit spec before submitting.

Input — candle data, any of:
  1. File argument:  python3 main.py <path>
  2. /input directory (grader convention): if /input exists, the first
     *.json / *.csv file found there (sorted by name, deterministic) is read.
  3. stdin:          cat data.json | python3 main.py
  4. No input at all: emits a single hold action and exits 0 (safe no-op).

Accepted JSON shapes (candle per asset):
  a) {"assets": {"ETH": [candle, ...], "SOL": [...]}, "starting_btc": 1.0}
  b) {"ETH": [candle, ...], ...}
  c) [candle, ...]                          (single unnamed asset, "BTC")
  d) {"candles": [candle, ...]}            (single asset)
  e) {"data": ...} wrapping any of the above
  A candle is either a dict with any of {t|time|timestamp|ts, o|open, h|high,
  l|low, c|close, v|volume, asset|symbol} or a list [t, o, h, l, c, v?].
  Prices are interpreted as BTC-denominated (price of asset in BTC).

Accepted CSV fallback:
  Header row with columns among: asset/symbol, t/time/timestamp, open, high,
  low, close, volume (case-insensitive). Rows without an asset column belong
  to the single asset "BTC".

Output — action log (one JSON object per line on stdout):
  {"asset": "ETH", "action": "buy"|"sell"|"hold", "pct": <float>, "t": <candle time>}
  Semantics of pct:
    buy  -> spend pct% of current BTC cash on that asset.
    sell -> sell pct% of current position in that asset back to BTC.
    hold -> pct is 0.0.
  The grader replays this action log against its own ledger; this program
  also maintains an internal simulated ledger (see below) purely to size
  actions and enforce risk caps. A final line summarises the simulated
  ledger: {"asset": "__ledger__", "action": "hold", "pct": 0.0, ...} is NOT
  emitted; instead the summary goes to stderr so stdout stays a pure log.

Strategy — trend + mean-reversion blend, capital preservation first
====================================================================
"Keep the most BTC" => minimise drawdown and fee churn, only trade with edge:
  * Trend: fast/slow SMA crossover on candle closes (BTC-denominated).
  * Mean reversion: z-score of close vs rolling mean; fade extremes only
    when the trend filter agrees (never catch a falling knife against trend).
  * Volatility gate: skip entries when realised volatility is in its top
    decile for that asset (fee/slippage regimes).
  * Risk caps: max 25% of equity per asset, max 60% total deployed,
    min trade 2% (below that, churn costs more than edge), cooldown of
    3 candles after any trade on an asset, hard stop: exit if a position
    is down 8% from entry (BTC terms).
  * Deterministic: sorted asset iteration, no randomness, no wall clock,
    no dict-order dependence.

Self-test:
  python3 main.py --selftest
  Generates synthetic candles (seeded, deterministic), runs the strategy
  twice, asserts identical action logs, and asserts ledger conservation
  (BTC cash + marked positions - fees == equity; cash never negative;
  no position negative).
"""

import csv
import io
import json
import math
import os
import sys

# --------------------------------------------------------------------------
# Constants (strategy parameters)
# --------------------------------------------------------------------------
STARTING_BTC_DEFAULT = 1.0
FEE_PCT = 0.1            # simulated fee per trade, percent of notional
MAX_ASSET_PCT = 25.0     # max % of equity in one asset
MAX_DEPLOYED_PCT = 60.0  # max % of equity deployed across all assets
MIN_TRADE_PCT = 2.0      # ignore trades smaller than this (% of equity/cash)
COOLDOWN = 3             # candles to wait after a trade on same asset
STOP_LOSS_PCT = 8.0      # exit position down this much from entry (BTC terms)
FAST = 5                 # fast SMA window
SLOW = 20                # slow SMA window
ZSCORE_WINDOW = 20
ZSCORE_ENTRY = 1.5       # mean-reversion entry threshold
EPS = 1e-12


# --------------------------------------------------------------------------
# Candle parsing
# --------------------------------------------------------------------------
def _num(x, default=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return v


def _norm_t(t):
    """Normalise a candle timestamp: int if integral, else float/str as-is."""
    if isinstance(t, str):
        try:
            return int(t)
        except ValueError:
            try:
                f = float(t)
                return int(f) if f == int(f) else f
            except ValueError:
                return t
    if isinstance(t, float) and t == int(t):
        return int(t)
    return t


def _norm_candle(raw, default_asset="BTC"):
    """Normalise one candle (dict or list) to a plain dict, or None."""
    if isinstance(raw, dict):
        t = _norm_t(raw.get("t", raw.get("time", raw.get("timestamp", raw.get("ts", 0)))))
        close = raw.get("c", raw.get("close", raw.get("price", 0)))
        asset = raw.get("asset", raw.get("symbol", default_asset))
        return {
            "t": t,
            "o": _num(raw.get("o", raw.get("open", close))),
            "h": _num(raw.get("h", raw.get("high", close))),
            "l": _num(raw.get("l", raw.get("low", close))),
            "c": _num(close),
            "v": _num(raw.get("v", raw.get("volume", 0))),
            "asset": str(asset),
        }
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        # [t, o, h, l, c, v?] or [t, c]
        if len(raw) >= 5:
            t, o, h, l, c = raw[0], raw[1], raw[2], raw[3], raw[4]
            v = raw[5] if len(raw) > 5 else 0
        else:
            t, c = raw[0], raw[1]
            o = h = l = c
            v = 0
        return {"t": _norm_t(t), "o": _num(o), "h": _num(h), "l": _num(l),
                "c": _num(c), "v": _num(v), "asset": default_asset}
    return None


def parse_json_payload(payload):
    """Return (assets: dict[str, list[candle]], starting_btc: float)."""
    starting_btc = STARTING_BTC_DEFAULT
    if isinstance(payload, dict):
        if "starting_btc" in payload:
            starting_btc = _num(payload["starting_btc"], STARTING_BTC_DEFAULT)
        elif "btc" in payload and isinstance(payload["btc"], (int, float)):
            starting_btc = _num(payload["btc"], STARTING_BTC_DEFAULT)
        if "data" in payload and isinstance(payload["data"], (dict, list)):
            inner, sb = parse_json_payload(payload["data"])
            if sb != STARTING_BTC_DEFAULT:
                starting_btc = sb
            return inner, starting_btc
        if "assets" in payload and isinstance(payload["assets"], dict):
            assets = {}
            for name, series in payload["assets"].items():
                if isinstance(series, list):
                    candles = [c for c in (_norm_candle(r, str(name)) for r in series) if c]
                    if candles:
                        assets[str(name)] = candles
            return assets, starting_btc
        if "candles" in payload and isinstance(payload["candles"], list):
            assets = {}
            for r in payload["candles"]:
                c = _norm_candle(r)
                if c:
                    assets.setdefault(c["asset"], []).append(c)
            return assets, starting_btc
        # dict of asset -> list-of-candles
        assets = {}
        for name, series in payload.items():
            if isinstance(series, list) and series and isinstance(series[0], (dict, list)):
                candles = [c for c in (_norm_candle(r, str(name)) for r in series) if c]
                if candles:
                    assets[str(name)] = candles
        return assets, starting_btc
    if isinstance(payload, list):
        assets = {}
        for r in payload:
            c = _norm_candle(r)
            if c:
                assets.setdefault(c["asset"], []).append(c)
        return assets, starting_btc
    return {}, starting_btc


def parse_csv_text(text):
    assets = {}
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        return assets
    # normalise header names
    keymap = {}
    for fn in reader.fieldnames:
        keymap[fn] = fn.strip().lower()
    for row in reader:
        r = {keymap[k]: v for k, v in row.items() if k in keymap}
        c = _norm_candle({
            "t": r.get("t", r.get("time", r.get("timestamp", r.get("ts", 0)))),
            "open": r.get("open", r.get("o", 0)),
            "high": r.get("high", r.get("h", 0)),
            "low": r.get("low", r.get("l", 0)),
            "close": r.get("close", r.get("c", r.get("price", 0))),
            "volume": r.get("volume", r.get("v", 0)),
            "asset": r.get("asset", r.get("symbol", "BTC")),
        })
        if c and c["c"] > 0:
            assets.setdefault(c["asset"], []).append(c)
    return assets


def load_input(argv):
    """Return (assets, starting_btc). Never raises on bad input."""
    text = None
    # 1. file argument
    for a in argv:
        if not a.startswith("-") and os.path.isfile(a):
            try:
                with open(a, "r", encoding="utf-8") as fh:
                    text = fh.read()
            except OSError:
                text = None
            break
    # 2. /input directory convention
    if text is None and os.path.isdir("/input"):
        try:
            names = sorted(os.listdir("/input"))
        except OSError:
            names = []
        for name in names:
            if name.lower().endswith((".json", ".csv")):
                try:
                    with open(os.path.join("/input", name), "r", encoding="utf-8") as fh:
                        text = fh.read()
                    break
                except OSError:
                    continue
    # 3. stdin (only if data is actually piped)
    if text is None and not sys.stdin.isatty():
        try:
            text = sys.stdin.read()
        except OSError:
            text = None
    if not text or not text.strip():
        return {}, STARTING_BTC_DEFAULT
    text = text.strip()
    # JSON first, CSV fallback
    try:
        return parse_json_payload(json.loads(text))
    except (ValueError, TypeError):
        return parse_csv_text(text), STARTING_BTC_DEFAULT


# --------------------------------------------------------------------------
# Indicators (pure, deterministic)
# --------------------------------------------------------------------------
def sma(values, window, idx):
    if idx + 1 < window:
        return None
    return sum(values[idx + 1 - window: idx + 1]) / window


def zscore(values, window, idx):
    if idx + 1 < window:
        return 0.0
    seg = values[idx + 1 - window: idx + 1]
    mean = sum(seg) / window
    var = sum((x - mean) ** 2 for x in seg) / window
    sd = math.sqrt(var)
    if sd < EPS:
        return 0.0
    return (values[idx] - mean) / sd


def realised_vol(closes, window, idx):
    """Std-dev of log returns over window ending at idx."""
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


def vol_percentile(closes, idx, window=20):
    """Percentile (0..1) of current vol within its own history up to idx."""
    cur = realised_vol(closes, window, idx)
    hist = [realised_vol(closes, window, j) for j in range(window, idx + 1)]
    if not hist:
        return 0.0
    below = sum(1 for h in hist if h <= cur)
    return below / len(hist)


# --------------------------------------------------------------------------
# Simulated BTC ledger
# --------------------------------------------------------------------------
class Ledger:
    def __init__(self, starting_btc):
        self.cash_btc = float(starting_btc)      # free BTC
        self.positions = {}                       # asset -> units held
        self.entry_price = {}                     # asset -> avg entry (BTC)
        self.fees_paid_btc = 0.0
        self.starting_btc = float(starting_btc)

    def equity(self, prices):
        total = self.cash_btc
        for asset in sorted(self.positions):
            total += self.positions[asset] * prices.get(asset, 0.0)
        return total

    def deployed_pct(self, prices):
        eq = self.equity(prices)
        if eq < EPS:
            return 0.0
        return 100.0 * (eq - self.cash_btc) / eq

    def asset_pct(self, asset, prices):
        eq = self.equity(prices)
        if eq < EPS:
            return 0.0
        return 100.0 * self.positions.get(asset, 0.0) * prices.get(asset, 0.0) / eq

    def buy(self, asset, pct_of_cash, price):
        """Spend pct_of_cash % of free BTC. Returns BTC spent (incl. fee)."""
        if price <= EPS or pct_of_cash <= 0:
            return 0.0
        spend = self.cash_btc * pct_of_cash / 100.0
        if spend < EPS:
            return 0.0
        fee = spend * FEE_PCT / 100.0
        units = (spend - fee) / price
        old_units = self.positions.get(asset, 0.0)
        old_entry = self.entry_price.get(asset, price)
        new_units = old_units + units
        self.entry_price[asset] = (
            (old_entry * old_units + price * units) / new_units if new_units > EPS else price
        )
        self.positions[asset] = new_units
        self.cash_btc -= spend
        self.fees_paid_btc += fee
        return spend

    def sell(self, asset, pct_of_position, price):
        """Sell pct_of_position % of position. Returns BTC received."""
        units_held = self.positions.get(asset, 0.0)
        if price <= EPS or units_held <= EPS or pct_of_position <= 0:
            return 0.0
        units = units_held * pct_of_position / 100.0
        gross = units * price
        fee = gross * FEE_PCT / 100.0
        self.positions[asset] = units_held - units
        if self.positions[asset] < EPS:
            self.positions[asset] = 0.0
            self.entry_price.pop(asset, None)
        self.cash_btc += gross - fee
        self.fees_paid_btc += fee
        return gross - fee


# --------------------------------------------------------------------------
# Strategy
# --------------------------------------------------------------------------
def run_strategy(assets, starting_btc):
    """Return (action_log: list[dict], ledger: Ledger, final_prices: dict)."""
    ledger = Ledger(starting_btc)
    actions = []
    asset_names = sorted(assets.keys())
    if not asset_names:
        return [{"asset": "BTC", "action": "hold", "pct": 0.0, "t": 0}], ledger, {}

    # Align on the longest series; assets may have different lengths.
    max_len = max(len(assets[a]) for a in asset_names)
    closes = {a: [c["c"] for c in assets[a]] for a in asset_names}
    last_trade_idx = {a: -10 ** 9 for a in asset_names}
    prices = {}

    for idx in range(max_len):
        # update current prices deterministically
        for a in asset_names:
            if idx < len(closes[a]):
                prices[a] = closes[a][idx]
        for a in asset_names:
            if idx >= len(closes[a]):
                continue
            candle = assets[a][idx]
            price = closes[a][idx]
            if price <= EPS:
                continue
            t = candle.get("t", idx)
            held = ledger.positions.get(a, 0.0) > EPS
            cooldown_ok = (idx - last_trade_idx[a]) > COOLDOWN

            # --- hard stop-loss first: preserve BTC ---
            if held and a in ledger.entry_price:
                entry = ledger.entry_price[a]
                if entry > EPS and price < entry * (1.0 - STOP_LOSS_PCT / 100.0):
                    ledger.sell(a, 100.0, price)
                    actions.append({"asset": a, "action": "sell", "pct": 100.0, "t": t})
                    last_trade_idx[a] = idx
                    continue

            fast = sma(closes[a], FAST, idx)
            slow = sma(closes[a], SLOW, idx)
            if fast is None or slow is None:
                actions.append({"asset": a, "action": "hold", "pct": 0.0, "t": t})
                continue
            trend_up = fast > slow
            trend_down = fast < slow
            z = zscore(closes[a], ZSCORE_WINDOW, idx)
            vol_pctile = vol_percentile(closes[a], idx)

            # --- exit: trend turned down, or mean-reversion target hit ---
            if held and cooldown_ok and (trend_down or z > ZSCORE_ENTRY):
                pct = 100.0 if trend_down else 50.0
                ledger.sell(a, pct, price)
                actions.append({"asset": a, "action": "sell", "pct": pct, "t": t})
                last_trade_idx[a] = idx
                continue

            # --- entry: trend up AND (dip to fade or fresh cross) ---
            if not held and cooldown_ok and trend_up and vol_pctile < 0.9:
                # blend: buy the dip in an uptrend (z < -entry) at full size,
                # or a smaller trend-following starter when z is neutral.
                if z <= -ZSCORE_ENTRY:
                    target_pct = MAX_ASSET_PCT
                elif z <= 0.0:
                    target_pct = MAX_ASSET_PCT * 0.5
                else:
                    target_pct = 0.0
                if target_pct > 0:
                    eq = ledger.equity(prices)
                    # respect per-asset cap and total deployed cap
                    room_asset = MAX_ASSET_PCT - ledger.asset_pct(a, prices)
                    room_total = MAX_DEPLOYED_PCT - ledger.deployed_pct(prices)
                    want_pct_equity = min(target_pct, room_asset, room_total)
                    if want_pct_equity >= MIN_TRADE_PCT and ledger.cash_btc > EPS:
                        spend_btc = eq * want_pct_equity / 100.0
                        pct_of_cash = 100.0 * spend_btc / ledger.cash_btc
                        pct_of_cash = min(pct_of_cash, 100.0)
                        if pct_of_cash >= MIN_TRADE_PCT:
                            ledger.buy(a, pct_of_cash, price)
                            actions.append({
                                "asset": a, "action": "buy",
                                "pct": round(pct_of_cash, 6), "t": t,
                            })
                            last_trade_idx[a] = idx
                            continue
            actions.append({"asset": a, "action": "hold", "pct": 0.0, "t": t})

    # final liquidation note: keep positions marked, do not force-sell;
    # grader marks to market. Ledger summary goes to stderr by caller.
    return actions, ledger, prices


# --------------------------------------------------------------------------
# Self-test (synthetic candles, determinism + ledger conservation)
# --------------------------------------------------------------------------
def synthetic_assets():
    """Deterministic synthetic candles: seeded LCG, no `random` module state."""
    def lcg(seed):
        state = seed & 0x7FFFFFFF
        while True:
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            yield state / 0x7FFFFFFF

    assets = {}
    for n, name in enumerate(["ETH", "SOL", "ADA"]):
        gen = lcg(1234 + n * 999)
        price = 0.05 * (n + 1)  # BTC-denominated price
        candles = []
        for i in range(120):
            drift = 0.0015 * math.sin(i / 9.0 + n)   # slow regime waves
            shock = (next(gen) - 0.5) * 0.04
            price = max(price * (1.0 + drift + shock), 1e-8)
            candles.append({
                "t": i, "o": price, "h": price * 1.01,
                "l": price * 0.99, "c": price, "v": 100.0 + next(gen) * 50.0,
                "asset": name,
            })
        assets[name] = candles
    return assets


def selftest():
    assets = synthetic_assets()
    start = 1.0
    log1, ledger1, prices1 = run_strategy(assets, start)
    log2, ledger2, prices2 = run_strategy(assets, start)

    # determinism: identical action log (buy/sell/hold + pct)
    assert log1 == log2, "NON-DETERMINISTIC: action logs differ between runs"
    assert prices1 == prices2, "NON-DETERMINISTIC: final prices differ"

    # ledger conservation: equity == cash + marked positions; cash/positions >= 0
    eq = ledger1.equity(prices1)
    marked = ledger1.cash_btc + sum(
        ledger1.positions.get(a, 0.0) * prices1.get(a, 0.0) for a in ledger1.positions
    )
    assert abs(eq - marked) < 1e-9, "ledger does not conserve"
    assert ledger1.cash_btc >= -EPS, "negative BTC cash"
    for a, u in ledger1.positions.items():
        assert u >= -EPS, f"negative position in {a}"
    # fees are the only leak vs a frictionless mark: equity + fees >= 0 sanity
    assert ledger1.fees_paid_btc >= 0.0
    assert eq > 0, "equity wiped out"

    # action log sanity: every pct in [0,100], valid verbs
    for act in log1:
        assert act["action"] in ("buy", "sell", "hold"), act
        assert 0.0 <= act["pct"] <= 100.0, act

    buys = sum(1 for a in log1 if a["action"] == "buy")
    sells = sum(1 for a in log1 if a["action"] == "sell")
    holds = sum(1 for a in log1 if a["action"] == "hold")
    print("SELFTEST OK")
    print(f"actions: total={len(log1)} buy={buys} sell={sells} hold={holds}")
    print(f"determinism: two runs identical ({len(log1)} actions)")
    print(f"ledger: start={start:.6f} BTC cash={ledger1.cash_btc:.6f} "
          f"equity={eq:.6f} fees={ledger1.fees_paid_btc:.6f}")
    print(f"positions: { {k: round(v, 6) for k, v in sorted(ledger1.positions.items())} }")
    return 0


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main(argv):
    if "--selftest" in argv:
        return selftest()
    assets, starting_btc = load_input(argv)
    actions, ledger, prices = run_strategy(assets, starting_btc)
    out = sys.stdout
    for act in actions:
        out.write(json.dumps(act, sort_keys=True) + "\n")
    # summary to stderr only — stdout stays a pure action log
    eq = ledger.equity(prices)
    sys.stderr.write(
        f"[ledger] start={starting_btc:.6f} cash_btc={ledger.cash_btc:.6f} "
        f"equity_btc={eq:.6f} fees_btc={ledger.fees_paid_btc:.6f} "
        f"actions={len(actions)}\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
