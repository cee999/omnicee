"""Guards for scanner setups, and the plain-English outlook for the day. Pure functions, no I/O."""
from __future__ import annotations

from math import sqrt
from statistics import mean, stdev
from typing import Any

from .core import wilson

DAY, HOUR = 86_400_000, 3_600_000
SESSIONS = (("Asia", 0, 7), ("London", 7, 12), ("New York", 12, 21))   # UTC
MIN_CALLS = 20          # never mute a setup on less evidence than this


def currencies(symbol: str) -> set[str]:
    return {symbol[:3], symbol[3:6]} if symbol in ("EURUSD", "GBPUSD", "USDJPY") else {"USD"}


def muted_setups(closed: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """(setup, timeframe) pairs whose own live results are losing even on a generous (95%) reading."""
    groups: dict[tuple[str, str], list[float]] = {}
    for c in closed:
        groups.setdefault((c["setup"], c["timeframe"]), []).append(c["r"])
    return {k for k, rs in groups.items() if len(rs) >= MIN_CALLS and mean(rs) + 1.645 * stdev(rs) / sqrt(len(rs)) < 0}


def guard(o: dict[str, Any], muted: set[tuple[str, str]], verdict: dict[str, Any] | None,
          events: list[dict[str, Any]], now: int) -> None:
    """Attach agree/conflict with the main signal and cap the quality of risky setups (in place)."""
    warnings: list[str] = []
    cap = 100
    official = verdict.get("lean") if verdict and verdict.get("status") in ("SIGNAL", "LIVE") else None
    o["signal"] = "none" if official is None else "agrees" if official == o["direction"] else "conflicts"
    if o["signal"] == "conflicts":
        cap, warnings = 59, [f"Conflicts with the main {official} signal"]
    news = [e for e in events if e.get("impact") == "high" and e.get("currency") in currencies(o["symbol"])
            and -15 * 60_000 <= e["time"] - now <= 30 * 60_000]
    if news:
        cap = min(cap, 59)
        warnings.append(f"High-impact news close by: {news[0].get('name')}")
    if (o["setup"], o["timeframe"]) in muted:
        cap = min(cap, 44)
        warnings.append("Muted: this setup has been losing on its own live record")
    o["warnings"] = warnings
    if o["quality"] > cap:
        o["quality"] = cap
        o["grade"] = "C" if cap >= 45 else "D"


def _ema(values: list[float], n: int) -> float:
    e, k = values[0], 2 / (n + 1)
    for v in values[1:]:
        e += k * (v - e)
    return e


def day_bias(days: list[dict[str, Any]]) -> int:
    """+1 / -1 only when price vs EMA20, EMA20 vs EMA50 and 5-day momentum all agree; else 0."""
    c = [d["close"] for d in days[-200:]]
    if len(c) < 50:
        return 0
    fast, slow = _ema(c, 20), _ema(c, 50)
    votes = [c[-1] > fast, fast > slow, c[-1] > c[-6]]
    return 1 if all(votes) else -1 if not any(votes) else 0


def bias_record(done: list[dict[str, Any]]) -> dict[str, Any]:
    """Replay the rule day by day using only earlier days: did the day close the way it leaned?"""
    calls = hits = 0
    for i in range(50, len(done)):
        b = day_bias(done[:i])
        if b and done[i]["close"] != done[i]["open"]:
            calls += 1
            hits += (done[i]["close"] > done[i]["open"]) == (b > 0)
    lo, _ = wilson(hits, calls)
    return {"calls": calls, "hitRate": round(hits / calls, 3) if calls else None,
            "proven": calls >= 30 and lo > 0.5}


def sessions(hours: list[dict[str, Any]], now: int) -> list[dict[str, Any]]:
    """Typical range and direction of each session over the last 20 completed ones."""
    out = []
    for name, start, end in SESSIONS:
        by_day: dict[int, list[dict[str, Any]]] = {}
        for r in hours:
            if start <= (r["time"] % DAY) // HOUR < end:
                by_day.setdefault(r["time"] // DAY, []).append(r)
        past = [v for d, v in sorted(by_day.items()) if d * DAY + end * HOUR <= now and len(v) >= end - start - 1][-20:]
        hour = (now % DAY) // HOUR
        out.append({"name": name, "utc": f"{start:02d}:00-{end:02d}:00", "days": len(past),
                    "status": "now" if start <= hour < end else "later" if hour < start else "done",
                    "typicalRange": mean(max(r["high"] for r in v) - min(r["low"] for r in v) for v in past) if past else None,
                    "closedUp": sum(v[-1]["close"] > v[0]["open"] for v in past) / len(past) if past else None})
    return out


def symbol_outlook(symbol: str, days: list[dict[str, Any]], hours: list[dict[str, Any]], reads: dict[str, Any],
                   verdict: dict[str, Any] | None, events: list[dict[str, Any]], now: int) -> dict[str, Any] | None:
    today = now // DAY
    done = [d for d in days if d["time"] // DAY < today]
    if len(done) < 15:
        return None
    y, bias = done[-1], day_bias(done)
    word = {1: "UP", -1: "DOWN", 0: "NO CLEAR DIRECTION"}[bias]
    adr = mean(d["high"] - d["low"] for d in done[-14:])
    live = [r for r in hours if r["time"] // DAY == today]
    used = (max(r["high"] for r in live) - min(r["low"] for r in live)) / adr if live and adr else None
    pivot = (y["high"] + y["low"] + y["close"]) / 3
    frames = [{"tf": tf, "trend": r.get("trend"), "rsi": r.get("rsi"), "squeeze": bool(r.get("squeeze"))}
              for tf, r in reads.items()]
    signal = verdict.get("lean") if verdict and verdict.get("status") in ("SIGNAL", "LIVE") else None
    cautions = []
    against = [f["tf"] for f in frames if bias and f["trend"] == ("DOWN" if bias > 0 else "UP")]
    if against:
        cautions.append(f"{', '.join(against)} trend is against the daily lean")
    if signal and bias and (signal == "BUY") != (bias > 0):
        cautions.append(f"The live {signal} signal is against the daily lean")
    if used is not None and used >= 0.9:
        cautions.append("Today has already moved about as far as a normal day")
    todays = sorted((e for e in events if e.get("impact") == "high" and e.get("currency") in currencies(symbol)
                     and e["time"] // DAY == today), key=lambda e: e["time"])
    if todays:
        cautions.append("High-impact news today can override the charts")
    record = bias_record(done)
    if bias == 0:
        text = "The daily chart is mixed. Expect two-way trading; wait for a signal."
    else:
        text = f"The daily chart leans {word.lower()}."
        if not record["proven"]:
            text += " In past data this lean has not clearly beaten a coin flip, so treat it as context only."
    return {"symbol": symbol, "bias": word, "summary": text, "record": record, "signal": signal, "cautions": cautions,
            "typicalDayRange": adr, "rangeUsed": used, "frames": frames, "sessions": sessions(hours, now),
            "levels": {"yesterdayHigh": y["high"], "yesterdayLow": y["low"], "pivot": pivot,
                       "r1": 2 * pivot - y["low"], "s1": 2 * pivot - y["high"]},
            "news": [{"name": e.get("name"), "time": e["time"]} for e in todays]}
