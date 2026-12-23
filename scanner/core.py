"""Pure chart-reading logic (no I/O, no clocks, no global state).

Everything here works on one (symbol, timeframe) candle series and obeys one rule:
**a signal at bar i may use only bars <= i.** That is what makes the historical event
study honest — the very function that flags a live setup is the one replayed over the
past — and it is enforced by a property test (truncate the future, signals must not move).

Trade definition used both live and in the study, so the statistics describe exactly the
trade shown on the card:  entry = close of the signal bar, stop = 1.5 ATR away,
target = 1.5 R, give up after 24 bars (timeout marked to market, clipped to [-1R, +1.5R]).
When stop and target are both inside one bar the stop is assumed hit first.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from features.indicators import atr, bollinger, ema, pct_rank, rsi
from features.structure import find_swings

STOP_ATR = 1.5
RR_T1 = 1.5
RR_T2 = 2.5
HORIZON = 24
MIN_BARS = 120
MIN_SAMPLE = 15
LEVEL_TOUCH_MIN = 2

SETUP_LABELS = {
    "trend_pullback": "Trend pullback",
    "range_breakout": "Range breakout",
    "sr_rejection": "Level rejection",
    "squeeze_breakout": "Volatility squeeze break",
    "exhaustion_reversal": "Exhaustion reversal",
    "liquidity_sweep": "Liquidity sweep",
    "break_retest": "Break & retest",
    "rsi_divergence": "RSI divergence",
}


# --------------------------------------------------------------------- context
class Ctx:
    """One candle series plus every indicator the detectors need, computed once."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.n = len(rows)
        f = lambda k: np.array([float(r[k]) for r in rows], dtype=np.float64)  # noqa: E731
        self.t = np.array([int(r["time"]) for r in rows], dtype=np.int64)
        self.o, self.h, self.lo, self.c = f("open"), f("high"), f("low"), f("close")
        self.v = np.array([float(r.get("volume") or 0.0) for r in rows], dtype=np.float64)
        self.atr = atr(self.h, self.lo, self.c, 14)
        self.ema20, self.ema50, self.ema200 = (ema(self.c, p) for p in (20, 50, 200))
        self.rsi = rsi(self.c, 14)
        up, mid, dn = bollinger(self.c, 20, 2.0)
        self.bb_up, self.bb_mid, self.bb_dn = up, mid, dn
        with np.errstate(divide="ignore", invalid="ignore"):
            self.bw = (up - dn) / mid
        self.bw_rank = pct_rank(np.nan_to_num(self.bw, nan=np.inf), 100)
        self.prev_hh20 = _prev_extreme(self.h, 20, np.max)
        self.prev_ll20 = _prev_extreme(self.lo, 20, np.min)
        self.swings = find_swings(self.h, self.lo, self.t, 2, 2)
        self._confirm = np.array([s.index + 2 for s in self.swings], dtype=np.int64)
        self._level_cache: dict[int, list[dict[str, float]]] = {}

    # -- candle anatomy (vectorised, no lookahead) ---------------------------
    def rng(self) -> np.ndarray:
        return np.maximum(self.h - self.lo, 1e-12)

    def body(self) -> np.ndarray:
        return np.abs(self.c - self.o)

    def lower_wick(self) -> np.ndarray:
        return np.minimum(self.o, self.c) - self.lo

    def upper_wick(self) -> np.ndarray:
        return self.h - np.maximum(self.o, self.c)

    # -- support / resistance ------------------------------------------------
    def levels_before(self, i: int) -> list[dict[str, float]]:
        """Clustered swing levels that were already *confirmed* at the close of bar i-1."""
        k = int(np.searchsorted(self._confirm, i - 1, side="right"))
        if k == 0:
            return []
        if k in self._level_cache:
            return self._level_cache[k]
        ref = self.atr[max(0, i - 1)]
        if not math.isfinite(ref) or ref <= 0:
            return []
        pts = sorted((s.price, s.index) for s in self.swings[max(0, k - 40):k])
        tol = 0.5 * ref
        clusters: list[list[tuple[float, int]]] = []
        for p, idx in pts:
            if clusters and abs(p - np.mean([q for q, _ in clusters[-1]])) <= tol:
                clusters[-1].append((p, idx))
            else:
                clusters.append([(p, idx)])
        out = [{"price": float(np.mean([q for q, _ in c])), "touches": len(c),
                "lastIndex": max(ix for _, ix in c)} for c in clusters if len(c) >= LEVEL_TOUCH_MIN]
        self._level_cache[k] = out
        return out


def _prev_extreme(a: np.ndarray, n: int, fn: Any) -> np.ndarray:
    """out[i] = fn(a[i-n:i]) — the PREVIOUS n bars, excluding bar i."""
    out = np.full(a.size, np.nan)
    if a.size > n:
        win = np.lib.stride_tricks.sliding_window_view(a, n)
        out[n:] = fn(win, axis=1)[:-1]
    return out


def trend_state(ctx: Ctx) -> np.ndarray:
    """+1 up, -1 down, 0 range, per bar (EMA stack + slope; falls back if EMA200 not formed)."""
    s = np.zeros(ctx.n, dtype=np.int8)
    slope = np.full(ctx.n, np.nan)
    if ctx.n > 10:
        slope[10:] = (ctx.ema50[10:] - ctx.ema50[:-10])
    long200 = np.where(np.isnan(ctx.ema200), True, ctx.ema50 > ctx.ema200)
    short200 = np.where(np.isnan(ctx.ema200), True, ctx.ema50 < ctx.ema200)
    up = (ctx.ema20 > ctx.ema50) & long200 & (slope > 0)
    dn = (ctx.ema20 < ctx.ema50) & short200 & (slope < 0)
    s[up] = 1
    s[dn] = -1
    return s


# ------------------------------------------------------------------- detectors
def signal_masks(ctx: Ctx, start: int = 0) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """setup -> (long_mask, short_mask). Value at i uses data <= i only.

    ``start`` skips the per-bar loops before that index (the live pass only needs the last few
    bars); masks at i >= start are identical to a full computation, earlier entries are False.
    """
    n = ctx.n
    lo30, lo40 = max(30, start), max(40, start)
    a = ctx.atr
    rg, body = ctx.rng(), ctx.body()
    bull = ctx.c > ctx.o
    bear = ctx.c < ctx.o
    ts = trend_state(ctx)
    zeros = lambda: np.zeros(n, dtype=bool)  # noqa: E731
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    with np.errstate(invalid="ignore"):
        # 1. trend pullback: trend intact, price tags the 20/50 EMA zone, reclaims it with a decisive candle
        zone_lo = np.minimum(ctx.ema20, ctx.ema50)
        zone_hi = np.maximum(ctx.ema20, ctx.ema50)
        strong_body = body >= 0.35 * rg
        pl = ((ts == 1) & (ctx.lo <= zone_hi + 0.1 * a) & (ctx.lo >= zone_lo - 0.8 * a)
              & bull & strong_body & (ctx.c > ctx.ema20))
        ps = ((ts == -1) & (ctx.h >= zone_lo - 0.1 * a) & (ctx.h <= zone_hi + 0.8 * a)
              & bear & strong_body & (ctx.c < ctx.ema20))
        out["trend_pullback"] = (pl, ps)

        # 2. range breakout: first close beyond the prior 20-bar extreme, with range expansion
        expand = rg >= 1.1 * np.roll(a, 1)
        first_up = ctx.c > ctx.prev_hh20
        first_dn = ctx.c < ctx.prev_ll20
        prev_up = np.roll(first_up, 1)
        prev_dn = np.roll(first_dn, 1)
        prev_up[0] = prev_dn[0] = False
        out["range_breakout"] = (first_up & ~prev_up & expand & bull,
                                 first_dn & ~prev_dn & expand & bear)

        # 3. level rejection: wick through a multi-touch level, close back on the right side
        rl, rs = zeros(), zeros()
        engulf_bull = np.zeros(n, dtype=bool)
        engulf_bear = np.zeros(n, dtype=bool)
        if n > 1:
            engulf_bull[1:] = bull[1:] & bear[:-1] & (ctx.c[1:] >= ctx.o[:-1]) & (ctx.o[1:] <= ctx.c[:-1])
            engulf_bear[1:] = bear[1:] & bull[:-1] & (ctx.c[1:] <= ctx.o[:-1]) & (ctx.o[1:] >= ctx.c[:-1])
        pin_bull = (ctx.lower_wick() >= 0.55 * rg) & bull
        pin_bear = (ctx.upper_wick() >= 0.55 * rg) & bear
        for i in range(lo30, n):
            ai = a[i]
            if not math.isfinite(ai) or ai <= 0:
                continue
            for lv in ctx.levels_before(i):
                p = lv["price"]
                if (ctx.lo[i] <= p + 0.15 * ai and ctx.lo[i] >= p - 0.7 * ai and ctx.c[i] > p
                        and (pin_bull[i] or engulf_bull[i])):
                    rl[i] = True
                if (ctx.h[i] >= p - 0.15 * ai and ctx.h[i] <= p + 0.7 * ai and ctx.c[i] < p
                        and (pin_bear[i] or engulf_bear[i])):
                    rs[i] = True
        out["sr_rejection"] = (rl, rs)

        # 4. squeeze release: bandwidth was in its lowest 15% last bar, now closes outside the band
        sq_prev = np.roll(ctx.bw_rank, 1) <= 0.15
        sq_prev[0] = False
        out["squeeze_breakout"] = (sq_prev & (ctx.c > ctx.bb_up) & bull,
                                   sq_prev & (ctx.c < ctx.bb_dn) & bear)

        # 5. exhaustion reversal: RSI stretched within the last 3 bars, then an engulfing candle
        rmin = np.full(n, np.nan)
        rmax = np.full(n, np.nan)
        for i in range(max(14, start - 2), n):
            rmin[i] = np.nanmin(ctx.rsi[max(0, i - 2):i + 1])
            rmax[i] = np.nanmax(ctx.rsi[max(0, i - 2):i + 1])
        out["exhaustion_reversal"] = (engulf_bull & (rmin < 30), engulf_bear & (rmax > 70))

        # 6. liquidity sweep: a wick takes out a recent swing extreme (resting stops) and closes back inside
        sl, ss = zeros(), zeros()
        sw_lo = [(s.index, s.price) for s in ctx.swings if not s.is_high]
        sw_hi = [(s.index, s.price) for s in ctx.swings if s.is_high]
        for i in range(lo30, n):
            ai = a[i]
            if not math.isfinite(ai) or ai <= 0:
                continue
            for si, sp in sw_lo:                       # swing confirmed (si+2) before bar i, within 80 bars
                if si + 2 > i - 1 or si < i - 80:
                    continue
                untouched = si + 3 >= i or ctx.lo[si + 3:i].min() >= sp
                if (untouched and ctx.lo[i] < sp - 0.05 * ai and ctx.c[i] > sp and bull[i]
                        and ctx.lower_wick()[i] >= 0.45 * rg[i]):
                    sl[i] = True
            for si, sp in sw_hi:
                if si + 2 > i - 1 or si < i - 80:
                    continue
                untouched = si + 3 >= i or ctx.h[si + 3:i].max() <= sp
                if (untouched and ctx.h[i] > sp + 0.05 * ai and ctx.c[i] < sp and bear[i]
                        and ctx.upper_wick()[i] >= 0.45 * rg[i]):
                    ss[i] = True
        out["liquidity_sweep"] = (sl, ss)

        # 7. break & retest: a multi-touch level broke decisively, price held beyond it, now retests it and holds
        bl, bs = zeros(), zeros()
        for i in range(lo40, n):
            ai = a[i]
            if not math.isfinite(ai) or ai <= 0:
                continue
            w0 = max(1, i - 8)
            for lv in ctx.levels_before(i):
                p = lv["price"]
                if bull[i] and p - 0.5 * ai <= ctx.lo[i] <= p + 0.25 * ai and ctx.c[i] > p:
                    brk = np.flatnonzero((ctx.c[w0:i] > p + 0.1 * ai) & (ctx.c[w0 - 1:i - 1] <= p))
                    if brk.size and i - (w0 + int(brk[0])) >= 2 and (ctx.c[w0 + int(brk[0]):i] > p - 0.3 * ai).all():
                        bl[i] = True
                if bear[i] and p - 0.25 * ai <= ctx.h[i] <= p + 0.5 * ai and ctx.c[i] < p:
                    brk = np.flatnonzero((ctx.c[w0:i] < p - 0.1 * ai) & (ctx.c[w0 - 1:i - 1] >= p))
                    if brk.size and i - (w0 + int(brk[0])) >= 2 and (ctx.c[w0 + int(brk[0]):i] < p + 0.3 * ai).all():
                        bs[i] = True
        out["break_retest"] = (bl, bs)

        # 8. RSI divergence, evaluated the bar the second swing is CONFIRMED (swing idx + 2)
        dl, ds = zeros(), zeros()
        for seq, is_low in ((sw_lo, True), (sw_hi, False)):
            for k in range(1, len(seq)):
                (bi, bp), (ai_, ap) = seq[k], seq[k - 1]
                i = bi + 2
                if i >= n or i < start or not 6 <= bi - ai_ <= 80 or not math.isfinite(a[i]):
                    continue
                if is_low and bp < ap - 0.1 * a[i] and ctx.rsi[bi] > ctx.rsi[ai_] + 3 and ctx.rsi[ai_] < 45 and bull[i]:
                    dl[i] = True
                if not is_low and bp > ap + 0.1 * a[i] and ctx.rsi[bi] < ctx.rsi[ai_] - 3 and ctx.rsi[ai_] > 55 and bear[i]:
                    ds[i] = True
        out["rsi_divergence"] = (dl, ds)

    for k, (lg, sh) in out.items():  # warm-up bars have NaN indicators: never signal there
        valid = np.isfinite(a) & (np.arange(n) >= 30)
        out[k] = (lg & valid, sh & valid)
    return out


# ------------------------------------------------------------------ simulation
def simulate(ctx: Ctx, i: int, direction: int, horizon: int = HORIZON) -> float | None:
    """R-multiple of the standard trade opened at close[i]; None if the future is not complete yet."""
    if i + horizon >= ctx.n or not math.isfinite(ctx.atr[i]) or ctx.atr[i] <= 0:
        return None
    entry, sd = ctx.c[i], STOP_ATR * ctx.atr[i]
    stop, tgt = entry - direction * sd, entry + direction * RR_T1 * sd
    for j in range(i + 1, i + horizon + 1):
        hit_stop = ctx.lo[j] <= stop if direction == 1 else ctx.h[j] >= stop
        hit_tgt = ctx.h[j] >= tgt if direction == 1 else ctx.lo[j] <= tgt
        if hit_stop:
            return -1.0
        if hit_tgt:
            return RR_T1
    r = direction * (ctx.c[i + horizon] - entry) / sd
    return float(min(max(r, -1.0), RR_T1))


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def summarize(results: list[float], base: list[float]) -> dict[str, Any]:
    n = len(results)
    wins = sum(1 for r in results if r >= RR_T1 - 1e-9)
    lo, hi = wilson(wins, n)
    bn = len(base)
    base_hit = (sum(1 for r in base if r >= RR_T1 - 1e-9) / bn) if bn else None
    exp = float(np.mean(results)) if n else None
    base_exp = float(np.mean(base)) if bn else None
    if n < MIN_SAMPLE:
        verdict = "insufficient"
    elif exp is not None and exp > 0 and base_hit is not None and lo >= base_hit:
        verdict = "supportive"
    elif exp is not None and exp > 0 and base_hit is not None and wins / n > base_hit:
        verdict = "mixed"
    else:
        verdict = "unsupported"
    return {"n": n, "wins": wins, "hitRate": round(wins / n, 4) if n else None,
            "ci95": [round(lo, 4), round(hi, 4)], "expectancyR": round(exp, 4) if exp is not None else None,
            "baselineHitRate": round(base_hit, 4) if base_hit is not None else None,
            "baselineExpectancyR": round(base_exp, 4) if base_exp is not None else None,
            "edgeR": round(exp - base_exp, 4) if exp is not None and base_exp is not None else None,
            "verdict": verdict}


# --------------------------------------------------------------------- studies
def _level_reaction(ctx: Ctx) -> dict[str, Any]:
    """How price behaved after FIRST touches of multi-touch levels (bounce / break / chop)."""
    bounce = brk = chop = 0
    last_touch: dict[float, int] = {}
    for i in range(40, ctx.n - 10):
        ai = ctx.atr[i]
        if not math.isfinite(ai) or ai <= 0:
            continue
        for lv in ctx.levels_before(i):
            p = lv["price"]
            key = round(p, 6)
            if i - last_touch.get(key, -99) < 6:
                continue
            from_above = ctx.c[i - 1] > p and ctx.lo[i] <= p + 0.2 * ai and ctx.c[i] > p - 0.3 * ai
            from_below = ctx.c[i - 1] < p and ctx.h[i] >= p - 0.2 * ai and ctx.c[i] < p + 0.3 * ai
            if not (from_above or from_below):
                continue
            last_touch[key] = i
            d = 1 if from_above else -1   # +1: level is support, expect a bounce up
            res = "chop"
            for j in range(i + 1, i + 11):
                if d * (ctx.c[j] - p) < -0.5 * ai:
                    res = "break"
                    break
                if ((ctx.h[j] - p) if d == 1 else (p - ctx.lo[j])) >= 1.0 * ai:
                    res = "bounce"
                    break
            bounce += res == "bounce"
            brk += res == "break"
            chop += res == "chop"
    n = bounce + brk + chop
    pct = lambda x: round(x / n, 3) if n else None  # noqa: E731
    return {"n": n, "bouncePct": pct(bounce), "breakPct": pct(brk), "chopPct": pct(chop)}


def study_series(ctx: Ctx) -> dict[str, Any]:
    """Heavy, cacheable pass over CLOSED bars: setup outcomes, baseline, level reaction, forward-return law."""
    masks = signal_masks(ctx)
    events: dict[str, list[float]] = {}
    for setup, (lg, sh) in masks.items():
        for direction, mask in ((1, lg), (-1, sh)):
            # One trade at a time: a new signal only counts once the previous one has had its full
            # HORIZON to resolve, so every result in the study is an independent trade.
            rs: list[float] = []
            last = -HORIZON
            for i in np.flatnonzero(mask):
                if int(i) - last < HORIZON:
                    continue
                r = simulate(ctx, int(i), direction)
                if r is not None:
                    rs.append(r)
                    last = int(i)
            events[f"{setup}:{'L' if direction == 1 else 'S'}"] = rs
    base = {"L": [], "S": []}
    for i in range(30, ctx.n - HORIZON, 1):
        for d, k in ((1, "L"), (-1, "S")):
            r = simulate(ctx, i, d)
            if r is not None:
                base[k].append(r)
    ts = trend_state(ctx)
    fwd = np.full(ctx.n, np.nan)
    h = 12
    if ctx.n > h:
        with np.errstate(invalid="ignore", divide="ignore"):
            fwd[:-h] = (ctx.c[h:] - ctx.c[:-h]) / ctx.atr[:-h]
    return {"events": events, "base": base, "reaction": _level_reaction(ctx),
            "fwd": fwd, "ts": ts, "lastTime": int(ctx.t[-1]) if ctx.n else 0}


# ------------------------------------------------------------------ live read
@dataclass
class Event:
    setup: str
    direction: int
    idx: int
    time: int
    entry: float
    stop: float
    t1: float
    t2: float
    atr: float
    confirmed: bool
    age: int
    reasons: list[str] = field(default_factory=list)


def _explain(ctx: Ctx, setup: str, i: int, d: int) -> list[str]:
    side = "bullish" if d == 1 else "bearish"
    a = ctx.atr[i]
    if setup == "trend_pullback":
        return [f"{'Up' if d == 1 else 'Down'}trend intact: EMA20 {'above' if d == 1 else 'below'} EMA50 and EMA50 sloping {'up' if d == 1 else 'down'}",
                f"Price pulled back into the 20/50 EMA zone and closed back {'above' if d == 1 else 'below'} EMA20 on a decisive {side} candle"]
    if setup == "range_breakout":
        return [f"First close beyond the prior 20-bar {'high' if d == 1 else 'low'} (previous bar had not broken)",
                f"Range expanded to {ctx.rng()[i] / a:.1f}x ATR on the breakout candle"]
    if setup == "sr_rejection":
        return ["Price wicked into a level that has held at least twice before",
                f"Closed back {'above' if d == 1 else 'below'} it with a {side} pin bar / engulfing candle"]
    if setup == "squeeze_breakout":
        return ["Bollinger bandwidth was in its lowest 15% of the last 100 bars (volatility squeeze)",
                f"Close broke the {'upper' if d == 1 else 'lower'} band — volatility expanding {side}"]
    if setup == "liquidity_sweep":
        return [f"Price wicked through a recent swing {'low' if d == 1 else 'high'} where stop orders rest, then closed back {'above' if d == 1 else 'below'} it",
                f"The long {'lower' if d == 1 else 'upper'} wick shows the stop-run was rejected — {side} reversal"]
    if setup == "break_retest":
        return [f"Price broke {'above' if d == 1 else 'below'} a level that had held at least twice and stayed beyond it",
                f"Now retesting that level from the {'top' if d == 1 else 'bottom'}: old {'resistance' if d == 1 else 'support'} is acting as {'support' if d == 1 else 'resistance'} ({side} candle)"]
    if setup == "rsi_divergence":
        return [f"Price made a {'lower low' if d == 1 else 'higher high'} but RSI did not follow — momentum is fading",
                f"The swing is confirmed and a {side} candle followed"]
    return [f"RSI was stretched ({'<30' if d == 1 else '>70'}) within the last 3 bars",
            f"{side.capitalize()} engulfing candle suggests the move is exhausted"]


def detect_live(ctx: Ctx, tf_ms: int, now_ms: int, max_age: int = 8) -> list[Event]:
    """Setups that fired within the last ``max_age`` bars and are neither stopped out nor at target."""
    if ctx.n < MIN_BARS:
        return []
    masks = signal_masks(ctx, start=max(0, ctx.n - 1 - max_age - 2))
    last_closed = bool(ctx.t[-1] + tf_ms <= now_ms)
    found: dict[tuple[str, int], Event] = {}
    for setup, (lg, sh) in masks.items():
        for d, mask in ((1, lg), (-1, sh)):
            # Newest first, and only where the condition switches on: an older firing of the
            # same setup must not hide a new one, and an unbroken run counts once.
            for j in range(ctx.n - 1, max(30, ctx.n - 1 - max_age) - 1, -1):
                if not mask[j] or mask[j - 1] or (setup, d) in found:
                    continue
                entry = float(ctx.c[j])
                sd = STOP_ATR * float(ctx.atr[j])
                stop, t1, t2 = entry - d * sd, entry + d * RR_T1 * sd, entry + d * RR_T2 * sd
                alive = True
                for k in range(j + 1, ctx.n):
                    if (ctx.lo[k] <= stop) if d == 1 else (ctx.h[k] >= stop):
                        alive = False
                        break
                    if (ctx.h[k] >= t1) if d == 1 else (ctx.lo[k] <= t1):
                        alive = False
                        break
                if alive:
                    found[(setup, d)] = Event(
                        setup, d, j, int(ctx.t[j]), entry, stop, t1, t2, float(ctx.atr[j]),
                        confirmed=(j < ctx.n - 1) or last_closed, age=ctx.n - 1 - j,
                        reasons=_explain(ctx, setup, j, d))
    return list(found.values())


def candle_read(ctx: Ctx, i: int) -> str:
    if i < 1:
        return "n/a"
    rg, body = ctx.rng()[i], ctx.body()[i]
    if body <= 0.1 * rg:
        return "doji (indecision)"
    if ctx.lower_wick()[i] >= 0.55 * rg and ctx.c[i] > ctx.o[i]:
        return "bullish pin bar (rejection of lower prices)"
    if ctx.upper_wick()[i] >= 0.55 * rg and ctx.c[i] < ctx.o[i]:
        return "bearish pin bar (rejection of higher prices)"
    if ctx.h[i] <= ctx.h[i - 1] and ctx.lo[i] >= ctx.lo[i - 1]:
        return "inside bar (compression, breakout pending)"
    if body >= 0.8 * rg:
        return "bullish marubozu (strong buying)" if ctx.c[i] > ctx.o[i] else "bearish marubozu (strong selling)"
    return "bullish candle" if ctx.c[i] > ctx.o[i] else "bearish candle"


def chart_read(ctx: Ctx, study: dict[str, Any], price: float) -> dict[str, Any]:
    """Current reading of the chart: trend, momentum, volatility, levels, reaction odds, forecast band."""
    i = ctx.n - 1
    a = float(ctx.atr[i])
    ts = int(trend_state(ctx)[i])
    levels = ctx.levels_before(ctx.n)  # confirmed through the last bar
    sup = sorted((lv for lv in levels if lv["price"] < price), key=lambda x: -x["price"])[:3]
    res = sorted((lv for lv in levels if lv["price"] >= price), key=lambda x: x["price"])[:3]
    fmt = lambda lv: {"price": round(lv["price"], 6), "touches": int(lv["touches"]),  # noqa: E731
                      "distAtr": round(abs(lv["price"] - price) / a, 2) if a else None}
    # forward-return law conditional on the current trend state (12 bars ahead, in ATR units)
    fwd, tsh = study["fwd"], study["ts"]
    m = min(len(fwd), len(tsh))
    sel = fwd[:m][(tsh[:m] == ts) & np.isfinite(fwd[:m])]
    basis = {1: "uptrend", -1: "downtrend", 0: "range"}[ts]
    if sel.size < 40:
        sel = fwd[:m][np.isfinite(fwd[:m])]
        basis = "all conditions (too few samples in this trend state)"
    forecast = None
    if sel.size >= 30 and a > 0:
        q = np.percentile(sel, [10, 25, 50, 75, 90])
        forecast = {"horizonBars": 12, "basis": basis, "n": int(sel.size),
                    "probUp": round(float((sel > 0).mean()), 3),
                    "p10": round(price + q[0] * a, 6), "p25": round(price + q[1] * a, 6),
                    "p50": round(price + q[2] * a, 6), "p75": round(price + q[3] * a, 6),
                    "p90": round(price + q[4] * a, 6)}
    return {
        "price": round(price, 6), "atr": round(a, 6), "atrPct": round(a / price * 100, 3) if price else None,
        "trend": {1: "UP", -1: "DOWN", 0: "RANGE"}[ts],
        "rsi": round(float(ctx.rsi[i]), 1) if math.isfinite(ctx.rsi[i]) else None,
        "squeeze": bool(ctx.bw_rank[i] <= 0.15) if math.isfinite(ctx.bw_rank[i]) else False,
        "bbPosition": round(float((ctx.c[i] - ctx.bb_dn[i]) / (ctx.bb_up[i] - ctx.bb_dn[i])), 2)
        if math.isfinite(ctx.bb_up[i]) and ctx.bb_up[i] > ctx.bb_dn[i] else None,
        "lastCandle": candle_read(ctx, i),
        "supports": [fmt(x) for x in sup], "resistances": [fmt(x) for x in res],
        "levelReaction": study["reaction"], "forecast": forecast,
        "bars": ctx.n, "lastBarTime": int(ctx.t[i]),
    }
