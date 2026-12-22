"""Market map: how the markets relate to each other right now.

Three things a desk wants on one screen, all computed from the candle history the system
already holds (no extra data source):

  * correlation   which markets move together, from hourly returns. Two open ideas in markets
                  with a high correlation are largely one bet; this shows it.
  * strength      the dollar against EUR, GBP and JPY, plus every market's move over 1 day and
                  5 days, ranked.
  * temperature   how stretched each market is from its 50-bar average (in ATRs) and how fast
                  it is moving now compared with its own recent history.

Everything is derived from closes the caller passes in. Nothing is simulated.
"""

from __future__ import annotations

import itertools
import math
from typing import Any

import numpy as np

H1_MS = 3_600_000
MIN_OVERLAP = 60        # shared hourly returns needed before a pair's correlation is shown
LOOKBACK = 240          # hourly bars used for correlation (10 days)
HIGH_CORR = 0.7

NAMES = {"XAUUSD": "Gold", "BTCUSDT": "Bitcoin", "ETHUSDT": "Ethereum", "USOIL": "Oil", "EURUSD": "EUR/USD",
         "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "UUP": "Dollar ETF (UUP)"}
# +1 if the pair rises when the dollar rises, -1 if it falls
USD_SIGN = {"EURUSD": -1, "GBPUSD": -1, "USDJPY": 1}


def _closes(rows: list[dict[str, Any]]) -> dict[int, float]:
    out: dict[int, float] = {}
    for r in rows:
        t, c = r.get("time"), r.get("close")
        if isinstance(t, (int, float)) and isinstance(c, (int, float)) and c > 0 and math.isfinite(c):
            out[int(t) // H1_MS * H1_MS] = float(c)
    return out


def _returns(closes: dict[int, float]) -> dict[int, float]:
    ts = sorted(closes)
    return {t: math.log(closes[t] / closes[p]) for p, t in itertools.pairwise(ts) if t - p == H1_MS}


def correlation(a: dict[int, float], b: dict[int, float]) -> tuple[float | None, int]:
    """Pearson correlation of two return series on the hours both traded."""
    common = sorted(set(a) & set(b))[-LOOKBACK:]
    if len(common) < MIN_OVERLAP:
        return None, len(common)
    x = np.array([a[t] for t in common])
    y = np.array([b[t] for t in common])
    if x.std() == 0 or y.std() == 0:
        return None, len(common)
    return float(np.corrcoef(x, y)[0, 1]), len(common)


def _pct_change(closes: dict[int, float], hours: int) -> float | None:
    ts = sorted(closes)
    if len(ts) < 2:
        return None
    last_t = ts[-1]
    past = [t for t in ts if t <= last_t - hours * H1_MS]
    if not past:
        return None
    return (closes[last_t] / closes[past[-1]] - 1) * 100


def _temperature(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(rows) < 80:
        return None
    h = np.array([r["high"] for r in rows], dtype=float)
    lo = np.array([r["low"] for r in rows], dtype=float)
    c = np.array([r["close"] for r in rows], dtype=float)
    prev = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(h - lo, np.maximum(np.abs(h - prev), np.abs(lo - prev)))
    atr = float(tr[-14:].mean())
    if atr <= 0:
        return None
    ma = float(c[-50:].mean())
    window = [float(tr[k - 14:k].mean()) for k in range(max(30, c.size - 120), c.size + 1, 6)]
    rank = (sum(1 for w in window if w <= atr) / len(window)) if window else 0.5
    stretch = (float(c[-1]) - ma) / atr
    return {"stretchAtr": round(stretch, 2), "speedPercentile": round(rank * 100),
            "atrPct": round(atr / float(c[-1]) * 100, 3)}


def _words_stretch(s: float) -> str:
    if abs(s) < 1:
        return "near its average"
    side = "above" if s > 0 else "below"
    if abs(s) < 2.5:
        return f"stretched {side} its average"
    return f"far {side} its average"


def build_market_map(h1: dict[str, list[dict[str, Any]]], symbols: list[str]) -> dict[str, Any]:
    """``h1`` maps symbol -> hourly candles (oldest first)."""
    closes = {s: _closes(h1.get(s, [])) for s in symbols}
    rets = {s: _returns(c) for s, c in closes.items() if len(c) > 2}
    have = [s for s in symbols if s in rets and len(rets[s]) >= MIN_OVERLAP]

    matrix: list[list[float | None]] = []
    pairs: list[dict[str, Any]] = []
    for i, a in enumerate(have):
        row: list[float | None] = []
        for j, b in enumerate(have):
            if i == j:
                row.append(1.0)
                continue
            r, n = correlation(rets[a], rets[b])
            row.append(round(r, 2) if r is not None else None)
            if j > i and r is not None and abs(r) >= HIGH_CORR:
                same = r > 0
                pairs.append({"a": a, "b": b, "r": round(r, 2), "n": n,
                              "meaning": f"{NAMES.get(a, a)} and {NAMES.get(b, b)} have moved "
                                         f"{'together' if same else 'in opposite directions'} lately, so "
                                         f"{'two ideas on both are mostly one bet' if same else 'a long on one and a long on the other would largely cancel'}."})
        matrix.append(row)
    pairs.sort(key=lambda p: -abs(p["r"]))

    movers: list[dict[str, Any]] = []
    for s in symbols:
        c = closes.get(s) or {}
        d1, d5 = _pct_change(c, 24), _pct_change(c, 120)
        if d1 is None and d5 is None:
            continue
        temp = _temperature(h1.get(s, []))
        movers.append({"symbol": s, "name": NAMES.get(s, s), "day": round(d1, 2) if d1 is not None else None,
                       "week": round(d5, 2) if d5 is not None else None, **(temp or {}),
                       "stretchWords": _words_stretch(temp["stretchAtr"]) if temp else None})
    movers.sort(key=lambda m: -(m["day"] if m["day"] is not None else -999))

    usd_parts = []
    for s, sign in USD_SIGN.items():
        d = _pct_change(closes.get(s) or {}, 24)
        if d is not None:
            usd_parts.append(sign * d)
    uup = _pct_change(closes.get("UUP") or {}, 24)
    if uup is not None:
        usd_parts.append(uup)
    usd = round(float(np.mean(usd_parts)), 2) if usd_parts else None
    if usd is None:
        dollar = None
    else:
        dollar = {"day": usd, "inputs": len(usd_parts),
                  "words": "The dollar is firmer against its peers today." if usd > 0.15
                  else "The dollar is softer against its peers today." if usd < -0.15 else "The dollar is flat against its peers today."}

    return {"ok": True, "symbols": have, "names": {s: NAMES.get(s, s) for s in have}, "matrix": matrix,
            "highlyRelated": pairs[:8], "movers": movers, "dollar": dollar,
            "missing": [s for s in symbols if s not in have], "window": f"last {LOOKBACK // 24} days of hourly returns",
            "note": "Correlation describes the recent past and changes quickly; it is not a prediction."}
