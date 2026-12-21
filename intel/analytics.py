"""Pure cross-market analytics. Every function takes plain candle rows / numbers and returns plain data.

Nothing here reads a clock or global state (``sessions`` takes ``now`` explicitly), so each result is
reproducible and unit-testable.  Candle rows are dicts with ``time`` (ms), ``high``, ``low``, ``close``.
"""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np


# --------------------------------------------------------------------- changes
def pct_change(rows: list[dict[str, Any]], bars: int) -> float | None:
    """Percent change of the last close vs ``bars`` bars earlier; None when history is too short."""
    if len(rows) <= bars or bars < 1:
        return None
    a, b = float(rows[-1 - bars]["close"]), float(rows[-1]["close"])
    return (b / a - 1.0) * 100.0 if a > 0 and math.isfinite(a) and math.isfinite(b) else None


def move_z(rows: list[dict[str, Any]], lag: int, min_obs: int = 30) -> tuple[float | None, float | None]:
    """(latest ``lag``-bar return in %, that return in units of its own historical std-dev).

    Standardising makes a 3% crypto move and a 0.4% FX move comparable: a z of +2 means
    "unusually strong for THIS market", whatever its normal volatility is."""
    c = np.array([float(r["close"]) for r in rows], dtype=float)
    if c.size < lag + min_obs:
        return None, None
    rets = c[lag:] / c[:-lag] - 1.0
    sd = float(np.std(rets[:-1])) if rets.size > 2 else 0.0
    last = float(rets[-1])
    return last * 100.0, (last / sd if sd > 1e-12 else None)


# ------------------------------------------------------------ currency strength
def currency_strength(changes: dict[str, float | None]) -> dict[str, Any]:
    """Relative strength of USD/EUR/GBP/JPY from the % moves of EURUSD, GBPUSD and USDJPY.

    Each currency's move against USD is measured (USD itself = 0; JPY is the inverse of USDJPY),
    then centred on the basket mean, so the four numbers always sum to zero: a currency is strong
    only RELATIVE to the others.  Fewer pairs just means fewer currencies are reported.
    """
    x: dict[str, float] = {}
    have = {k: v for k, v in changes.items() if v is not None and math.isfinite(v)}
    if "EURUSD" in have:
        x["EUR"] = have["EURUSD"]
    if "GBPUSD" in have:
        x["GBP"] = have["GBPUSD"]
    if "USDJPY" in have:
        x["JPY"] = -have["USDJPY"]
    if not x:
        return {"currencies": [], "basis": "needs EURUSD, GBPUSD or USDJPY"}
    x["USD"] = 0.0
    mean = sum(x.values()) / len(x)
    rows = sorted(({"ccy": c, "strength": round(v - mean, 3)} for c, v in x.items()), key=lambda r: -r["strength"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return {"currencies": rows, "basis": "move vs USD, centred on the basket mean"}


# ------------------------------------------------------------------ correlation
def correlation_matrix(series: dict[str, list[dict[str, Any]]], lookback: int = 120,
                       min_overlap: int = 40, notable: float = 0.6) -> dict[str, Any]:
    """Pearson correlation of log returns, aligned on bar timestamps (so 24/7 crypto and
    weekday FX are only compared where both traded).  Pairs with too little overlap are null."""
    syms = [s for s, rows in series.items() if len(rows) > min_overlap]
    rets: dict[str, dict[int, float]] = {}
    for s in syms:
        rows = series[s][-(lookback + 1):]
        rets[s] = {int(rows[i]["time"]): math.log(float(rows[i]["close"]) / float(rows[i - 1]["close"]))
                   for i in range(1, len(rows)) if float(rows[i]["close"]) > 0 and float(rows[i - 1]["close"]) > 0}
    n = len(syms)
    mat: list[list[float | None]] = [[None] * n for _ in range(n)]
    cnt = [[0] * n for _ in range(n)]
    pairs: list[dict[str, Any]] = []
    for i in range(n):
        mat[i][i], cnt[i][i] = 1.0, len(rets[syms[i]])
        for j in range(i + 1, n):
            common = sorted(set(rets[syms[i]]) & set(rets[syms[j]]))
            cnt[i][j] = cnt[j][i] = len(common)
            if len(common) < min_overlap:
                continue
            a = np.array([rets[syms[i]][t] for t in common])
            b = np.array([rets[syms[j]][t] for t in common])
            if a.std() < 1e-12 or b.std() < 1e-12:
                continue
            r = float(np.corrcoef(a, b)[0, 1])
            mat[i][j] = mat[j][i] = round(r, 3)
            if abs(r) >= notable:
                pairs.append({"a": syms[i], "b": syms[j], "r": round(r, 3), "n": len(common)})
    pairs.sort(key=lambda p: -abs(p["r"]))
    # connected components of |r| >= 0.7: assets that are effectively the same bet
    parent = {s: s for s in syms}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for p in pairs:
        if abs(p["r"]) >= 0.7:
            parent[find(p["a"])] = find(p["b"])
    groups: dict[str, list[str]] = {}
    for s in syms:
        groups.setdefault(find(s), []).append(s)
    return {"symbols": syms, "matrix": mat, "overlap": cnt, "notable": pairs[:12],
            "clusters": [sorted(g) for g in groups.values() if len(g) > 1], "lookback": lookback}


# ------------------------------------------------------------------- volatility
def volatility_regime(rows: list[dict[str, Any]], period: int = 14, lookback: int = 250) -> dict[str, Any] | None:
    """Current ATR% and where it sits in its own recent distribution (percentile)."""
    if len(rows) < period + 40:
        return None
    h = np.array([float(r["high"]) for r in rows])
    lo = np.array([float(r["low"]) for r in rows])
    c = np.array([float(r["close"]) for r in rows])
    tr = np.maximum(h[1:] - lo[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(lo[1:] - c[:-1])))
    atr = np.convolve(tr, np.ones(period) / period, mode="valid")
    atr_pct = atr / c[period:] * 100.0
    window = atr_pct[-lookback:]
    pct = float((window <= window[-1]).mean() * 100.0)
    label = "quiet" if pct < 20 else "normal" if pct < 60 else "elevated" if pct < 85 else "extreme"
    return {"atrPct": round(float(window[-1]), 4), "percentile": round(pct, 1), "label": label,
            "median": round(float(np.median(window)), 4)}


# ---------------------------------------------------------------------- sessions
_SESSIONS = (
    ("Sydney", "Australia/Sydney", time(7, 0), time(16, 0)),
    ("Tokyo", "Asia/Tokyo", time(9, 0), time(18, 0)),
    ("London", "Europe/London", time(8, 0), time(17, 0)),
    ("New York", "America/New_York", time(8, 0), time(17, 0)),
)


def sessions(now: datetime) -> dict[str, Any]:
    """Which FX sessions are open at ``now`` (tz-aware), minutes to the next open/close, DST-correct.
    Sessions are modelled as local-time weekday windows; weekends are closed. Crypto trades 24/7."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    out = []
    for name, tzname, op, cl in _SESSIONS:
        tz = ZoneInfo(tzname)
        local = now.astimezone(tz)
        is_open, minutes, nxt = False, None, None
        for d in range(0, 9):
            day = (local + timedelta(days=d)).date()
            if day.weekday() >= 5:
                continue
            start = datetime.combine(day, op, tz)
            end = datetime.combine(day, cl, tz)
            if now < end:
                if now >= start:
                    is_open, minutes, nxt = True, round((end - now).total_seconds() / 60), "closes"
                else:
                    minutes, nxt = round((start - now).total_seconds() / 60), "opens"
                break
        out.append({"name": name, "open": is_open, "minutes": minutes, "next": nxt, "localTime": local.strftime("%H:%M")})
    open_names = [s["name"] for s in out if s["open"]]
    overlap = "London / New York" if {"London", "New York"} <= set(open_names) else \
        "Tokyo / London" if {"Tokyo", "London"} <= set(open_names) else \
        "Sydney / Tokyo" if {"Sydney", "Tokyo"} <= set(open_names) else None
    liquidity = ("peak" if overlap == "London / New York" else "high" if len(open_names) >= 2
                 else "moderate" if open_names else "thin")
    return {"sessions": out, "open": open_names, "overlap": overlap, "liquidity": liquidity,
            "fxWeekend": fx_weekend(now)}


def fx_weekend(now: datetime) -> bool:
    """Spot FX is shut from Friday 17:00 to Sunday 17:00 New York time."""
    ny = now.astimezone(ZoneInfo("America/New_York"))
    return ny.weekday() == 5 or (ny.weekday() == 4 and ny.hour >= 17) or (ny.weekday() == 6 and ny.hour < 17)


# ------------------------------------------------------------------ risk regime
# Sign = how the asset normally behaves when investors take risk. Weight = how reliable that is.
RISK_WEIGHTS: dict[str, tuple[float, str]] = {
    "BTCUSDT": (1.0, "risk asset"), "ETHUSDT": (0.8, "risk asset"), "USDJPY": (0.6, "yen carry (up = risk-on)"),
    "USOIL": (0.4, "cyclical demand"), "GBPUSD": (0.3, "high-beta FX"), "EURUSD": (0.3, "high-beta FX"),
    "XAUUSD": (-0.6, "safe haven"), "UUP": (-0.8, "dollar bid = risk-off"),
}


def risk_regime(z: dict[str, float | None]) -> dict[str, Any]:
    """Risk-on / risk-off composite from standardised 5-day moves. Fully explained component by component."""
    comps, num, den = [], 0.0, 0.0
    for sym, (w, why) in RISK_WEIGHTS.items():
        v = z.get(sym)
        if v is None or not math.isfinite(v):
            continue
        v = max(-3.0, min(3.0, v))                       # one wild market cannot own the verdict
        comps.append({"symbol": sym, "z": round(v, 2), "weight": w, "why": why, "contribution": round(w * v, 2)})
        num += w * v
        den += abs(w)
    if den == 0:
        return {"score": None, "label": "UNKNOWN", "components": [], "coverage": 0.0}
    score = max(-100, min(100, round(num / den * 40)))
    label = "RISK-ON" if score >= 25 else "RISK-OFF" if score <= -25 else "MIXED"
    comps.sort(key=lambda c: -abs(c["contribution"]))
    return {"score": score, "label": label, "components": comps,
            "coverage": round(den / sum(abs(w) for w, _ in RISK_WEIGHTS.values()), 2)}
