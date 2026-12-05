"""PatternAgent — chart patterns, harmonics, Wyckoff, volume divergence.

Port of Node `agents/pattern-agent.js`. Pivot-based detectors (H&S, double
top/bottom, triangles, flags, wedges, cup & handle), harmonic ratios
(Gartley/Bat/Butterfly/Crab/ABCD), Wyckoff phase/events, and OBV/CMF
divergence, aggregated into a point-based vote.
"""

from __future__ import annotations

import numpy as np

from contracts.signals import AgentVote, Direction

from .base import Agent, AgentContext


def _pivots(high: np.ndarray, low: np.ndarray, strength: int = 3) -> tuple[list[int], list[int]]:
    highs, lows = [], []
    n = high.size
    for i in range(strength, n - strength):
        window = slice(i - strength, i + strength + 1)
        if high[i] >= high[window].max():
            highs.append(i)
        if low[i] <= low[window].min():
            lows.append(i)
    return highs, lows


def _chart_patterns(o: np.ndarray, h: np.ndarray, lo: np.ndarray, c: np.ndarray,
                    price: float) -> tuple[float, float, list[str]]:
    """Returns (bull_points, bear_points, reasons)."""
    bull = bear = 0.0
    reasons: list[str] = []
    hi_p, lo_p = _pivots(h, lo)
    hi_p = [i for i in hi_p if i >= h.size - 60][-3:]
    lo_p = [i for i in lo_p if i >= lo.size - 60][-3:]

    if len(hi_p) == 3:
        a, head, b = hi_p
        if h[head] > h[a] and h[head] > h[b] and abs(h[a] - h[b]) / h[a] < 0.03 and c[-1] < h[b]:
            bear += 0.9 * 2
            reasons.append("head & shoulders broken")
    if len(lo_p) == 3:
        a, head, b = lo_p
        if lo[head] < lo[a] and lo[head] < lo[b] and abs(lo[a] - lo[b]) / lo[a] < 0.03 and c[-1] > lo[b]:
            bull += 0.9 * 2
            reasons.append("inverse head & shoulders broken")
    if len(hi_p) >= 2:
        p1, p2 = hi_p[-2], hi_p[-1]
        if abs(h[p1] - h[p2]) / h[p1] < 0.025 and p2 - p1 >= 5:
            bear += 0.85 * 2
            reasons.append("double top")
    if len(lo_p) >= 2:
        p1, p2 = lo_p[-2], lo_p[-1]
        if abs(lo[p1] - lo[p2]) / lo[p1] < 0.025 and p2 - p1 >= 5:
            bull += 0.85 * 2
            reasons.append("double bottom")
    if len(hi_p) >= 2 and len(lo_p) >= 2:
        hi_slope = h[hi_p[-1]] - h[hi_p[0]]
        lo_slope = lo[lo_p[-1]] - lo[lo_p[0]]
        if hi_slope < 0.001 * price and lo_slope > 0:
            bull += 0.75 * 2
            reasons.append("ascending triangle")
        elif lo_slope > -0.001 * price and hi_slope < 0:
            bear += 0.75 * 2
            reasons.append("descending triangle")
    pole = c[-25:-10]
    if pole.size == 15:
        pole_move = (pole[-1] - pole[0]) / pole[0]
        flag = c[-10:]
        flag_size = (flag.max() - flag.min()) / price
        pole_size = abs(pole_move)
        if pole_size > 0.03 and flag_size < 0.5 * pole_size:
            if pole_move > 0:
                bull += 0.72 * 2
                reasons.append("bull flag")
            else:
                bear += 0.72 * 2
                reasons.append("bear flag")
    if len(hi_p) >= 2 and len(lo_p) >= 2:
        hs = np.polyfit(hi_p, h[hi_p], 1)[0]
        ls = np.polyfit(lo_p, lo[lo_p], 1)[0]
        if hs > 0 and ls > 0 and ls > hs:
            bear += 0.70 * 2
            reasons.append("rising wedge")
        elif hs < 0 and ls < 0 and hs < ls:
            bull += 0.70 * 2
            reasons.append("falling wedge")
    return bull, bear, reasons


# Harmonic (XABCD) tolerances. Ratios are fractions of the XA leg unless noted.
_H_TOL = 0.05
_H_BC = (0.382, 0.886)       # C retraces 38.2-88.6% of AB
_H_MAX_D_AGE = 20            # D must be a recent swing, in bars
_H_PRICE_BAND = 0.25         # price may sit at most this far (x XA) beyond D, in the pattern's direction


def _zigzag(high: np.ndarray, low: np.ndarray, strength: int = 3) -> list[tuple[int, str, float]]:
    """Alternating swing points (index, "H"|"L", price), oldest first.

    Raw pivots can repeat a side (two highs in a row); a harmonic needs strict
    alternation, so consecutive same-side pivots collapse to the more extreme.
    """
    hi_p, lo_p = _pivots(high, low, strength)
    raw = sorted([(i, "H", float(high[i])) for i in hi_p] + [(i, "L", float(low[i])) for i in lo_p])
    out: list[tuple[int, str, float]] = []
    for pt in raw:
        if out and pt[0] == out[-1][0]:
            continue                                  # one bar cannot be both swings
        if out and pt[1] == out[-1][1]:
            more_extreme = pt[2] > out[-1][2] if pt[1] == "H" else pt[2] < out[-1][2]
            if more_extreme:
                out[-1] = pt
            continue
        out.append(pt)
    return out


def _in(x: float, lo: float, hi: float) -> bool:
    return lo - _H_TOL <= x <= hi + _H_TOL


def _harmonics(h: np.ndarray, lo: np.ndarray, price: float) -> tuple[float, float, list[str]]:
    """Gartley / Bat / Butterfly / Crab on the last five alternating swings X-A-B-C-D.

    D is the completion point, so it decides direction: a pattern whose D is a
    swing LOW is a buy zone (bullish), one whose D is a swing HIGH is a sell
    zone. D is measured from A in units of XA: below 1 is a retracement of XA,
    above 1 an extension beyond X. Only a fresh pattern counts: D must be a
    recent swing and price must still be at D, not already run away from it
    or through it.
    """
    pts = _zigzag(h, lo)
    if len(pts) < 5:
        return 0.0, 0.0, []
    (_, x_side, X), (_, _, A), (_, _, B), (_, _, C), (d_idx, _, D) = pts[-5:]
    xa, ab_len = abs(A - X), abs(B - A)
    if xa == 0 or ab_len == 0 or h.size - 1 - d_idx > _H_MAX_D_AGE:
        return 0.0, 0.0, []

    bullish = x_side == "L"                           # L-H-L-H-L ends on a low
    drift = (price - D) if bullish else (D - price)   # how far price has moved in the trade direction
    if not -_H_TOL * xa <= drift <= _H_PRICE_BAND * xa:
        return 0.0, 0.0, []

    ab, bc, ad = ab_len / xa, abs(C - B) / ab_len, abs(D - A) / xa
    if not _in(bc, *_H_BC):
        return 0.0, 0.0, []
    if abs(ab - 0.618) < _H_TOL and abs(ad - 0.786) < _H_TOL:
        name = "gartley"
    elif _in(ab, 0.382, 0.5) and abs(ad - 0.886) < _H_TOL:
        name = "bat"
    elif abs(ab - 0.786) < _H_TOL and 1.27 <= ad <= 1.618:
        name = "butterfly"
    elif _in(ab, 0.382, 0.618) and abs(ad - 1.618) < 2 * _H_TOL:
        name = "crab"
    else:
        return 0.0, 0.0, []
    return (3.0, 0.0, [name]) if bullish else (0.0, 3.0, [name])


def _wyckoff(o: np.ndarray, h: np.ndarray, lo: np.ndarray, c: np.ndarray,
             v: np.ndarray) -> tuple[float, float, list[str]]:
    bull = bear = 0.0
    reasons: list[str] = []
    n = c.size
    if n < 60:
        return bull, bear, reasons
    avg_vol30 = float(v[-30:].mean())
    range_recent = float((h[-20:] - lo[-20:]).mean())
    range_all = float((h[-60:] - lo[-60:]).mean())
    contracting = range_recent < 0.7 * range_all
    vol20, vol60 = float(v[-20:].mean()), float(v[-60:].mean())
    pos = (c[-1] - float(lo[-60:].min())) / max(float(h[-60:].max() - lo[-60:].min()), 1e-12)
    if pos < 0.4 and (vol20 < 0.8 * vol60 or contracting):
        bull += 0.75 * 3
        reasons.append("wyckoff accumulation")
    elif pos > 0.6 and (vol20 > 1.2 * vol60 or contracting):
        bear += 0.75 * 3
        reasons.append("wyckoff distribution")
    # Events (last 40 bars)
    for i in range(max(n - 40, 1), n):
        if v[i] > 2 * avg_vol30 and c[i] < o[i] and pos < 0.35:
            bull += 10 / 100 * 3
            reasons.append("selling climax")
        elif v[i] > 2 * avg_vol30 and c[i] > o[i] and pos > 0.65:
            bear += 10 / 100 * 3
            reasons.append("buying climax")
    return bull, bear, reasons


class PatternAgent(Agent):
    name = "pattern"
    base_weight = 6.0
    min_bars = 50

    def evaluate(self, ctx: AgentContext) -> AgentVote:
        s = ctx.snapshot.primary()
        o = np.asarray(s.open, dtype=float)
        h = np.asarray(s.high, dtype=float)
        lo = np.asarray(s.low, dtype=float)
        c = np.asarray(s.close, dtype=float)
        v = np.asarray(s.volume if s.volume is not None and len(s.volume) == len(c) else np.ones(len(c)), dtype=float)
        price = float(c[-1])
        reasons: list[str] = []
        bull = bear = 0.0

        b1, b2, r1 = _chart_patterns(o, h, lo, c, price)
        bull += b1
        bear += b2
        reasons.extend(r1)
        b3, b4, r2 = _harmonics(h, lo, price)
        bull += b3
        bear += b4
        reasons.extend(r2)
        b5, b6, r3 = _wyckoff(o, h, lo, c, v)
        bull += b5
        bear += b6
        reasons.extend(r3)

        # OBV + CMF divergence (last 20)
        if c.size >= 20:
            direction_sign = np.sign(c[1:] - c[:-1])
            obv = np.concatenate([[0], np.cumsum(direction_sign * v[1:])])
            obv_slope = float(np.polyfit(np.arange(20, dtype=float), obv[-20:], 1)[0])
            price_slope = float(np.polyfit(np.arange(20, dtype=float), c[-20:], 1)[0])
            if price_slope <= 0 < obv_slope:
                bull += 1.5
                reasons.append("bullish obv divergence")
            elif price_slope >= 0 > obv_slope:
                bear += 1.5
                reasons.append("bearish obv divergence")
            mfm = ((c - lo) - (h - c)) / np.where(h - lo > 0, h - lo, 1)
            cmf = float((mfm[-20:] * v[-20:]).sum() / max(v[-20:].sum(), 1e-12))
            if cmf > 0.05:
                bull += 1
            elif cmf < -0.05:
                bear += 1

        if bull > bear + 0.5:
            direction = Direction.LONG
            score = round(min(100.0, abs(bull - bear) / max(bull + bear, 1) * 100), 2) / 100
            signed = score
        elif bear > bull + 0.5:
            direction = Direction.SHORT
            score = round(min(100.0, abs(bull - bear) / max(bull + bear, 1) * 100), 2) / 100
            signed = -score
        else:
            return AgentVote(agent=self.name, direction=Direction.FLAT, score=0.0,
                             confidence=min(1.0, max(bull, bear) / 10), weight=self.base_weight,
                             evidence=reasons[:6])
        return AgentVote(agent=self.name, direction=direction, score=round(signed, 4),
                         confidence=round(min(1.0, score), 3), weight=self.base_weight,
                         evidence=reasons[:6])
