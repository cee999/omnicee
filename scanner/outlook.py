"""Guards for scanner setups, and the plain-English outlook for the day. Pure functions, no I/O."""
from __future__ import annotations

from math import sqrt
from statistics import mean, stdev
from typing import Any

from services.market_hours import WEEKLY_FX, is_open, schedule_for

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


def plan(levels: dict[str, float], price: float, adr: float) -> dict[str, Any]:
    """Nearest mapped levels either side of the price: the trigger, then the level after it.
    A level within 5% of a normal day's range counts as "already there" and is skipped."""
    gap = 0.05 * adr
    above = sorted({v for v in levels.values() if v > price + gap})
    below = sorted({v for v in levels.values() if v < price - gap}, reverse=True)

    def pick(xs: list[float], i: int) -> float | None:
        if not xs or i == 0:
            return xs[0] if xs else None
        # a target sitting on top of its trigger is no target: keep a tenth of a day between them
        return next((v for v in xs[1:] if abs(v - xs[0]) >= 0.1 * adr), None)

    return {"upTrigger": pick(above, 0), "upTarget": pick(above, 1),
            "downTrigger": pick(below, 0), "downTarget": pick(below, 1)}


def odds(done: list[dict[str, Any]], bias: int) -> dict[str, Any] | None:
    """On past days with the same starting lean: how often price traded beyond the day before."""
    like = [i for i in range(50, len(done)) if day_bias(done[:i]) == bias]
    if len(like) < MIN_CALLS:
        return None
    return {"days": len(like),
            "aboveHigh": sum(done[i]["high"] > done[i - 1]["high"] for i in like) / len(like),
            "belowLow": sum(done[i]["low"] < done[i - 1]["low"] for i in like) / len(like)}


def symbol_outlook(symbol: str, days: list[dict[str, Any]], hours: list[dict[str, Any]], reads: dict[str, Any],
                   verdict: dict[str, Any] | None, events: list[dict[str, Any]], now: int,
                   price: float | None = None) -> dict[str, Any] | None:
    today = now // DAY
    closed = is_open(symbol, now) is False
    # once the market has shut, the latest daily bar is finished and belongs to the history
    done = [d for d in days if closed or d["time"] // DAY < today]
    if len(done) < 15:
        return None
    # weekend stub bars are not a trading day, so they never supply "yesterday's" levels
    weekly = schedule_for(symbol) == WEEKLY_FX
    traded = [d for d in done if not weekly or ((d["time"] + 12 * HOUR) // DAY + 3) % 7 < 5]
    y, bias = (traded or done)[-1], day_bias(done)
    word = {1: "UP", -1: "DOWN", 0: "NO CLEAR DIRECTION"}[bias]
    adr = mean(d["high"] - d["low"] for d in done[-14:])
    live = [r for r in hours if r["time"] // DAY == today]
    used = (max(r["high"] for r in live) - min(r["low"] for r in live)) / adr if live and adr else None
    pivot = (y["high"] + y["low"] + y["close"]) / 3
    frames = [{"tf": tf, "trend": r.get("trend"), "rsi": r.get("rsi"), "squeeze": bool(r.get("squeeze"))}
              for tf, r in reads.items()]
    signal = verdict.get("lean") if verdict and verdict.get("status") in ("SIGNAL", "LIVE") else None
    levels = {"yesterdayHigh": y["high"], "yesterdayLow": y["low"], "pivot": pivot,
              "r1": 2 * pivot - y["low"], "s1": 2 * pivot - y["high"],
              "r2": pivot + y["high"] - y["low"], "s2": pivot - (y["high"] - y["low"])}
    cautions = []
    against = [f["tf"] for f in frames if bias and f["trend"] == ("DOWN" if bias > 0 else "UP")]
    if against:
        names = {"M15": "15-minute", "H1": "1-hour", "H4": "4-hour"}
        cautions.append(f"The {', '.join(names.get(t, t) for t in against)} chart is going the other way")
    if signal and bias and (signal == "BUY") != (bias > 0):
        cautions.append(f"The app's {signal} signal points the other way")
    stretched = [f["rsi"] for f in frames if f["tf"] in ("H4", "D1") and f["rsi"] is not None]
    if any(r >= 70 for r in stretched):
        cautions.append("Price has risen fast recently and may pause or pull back")
    if any(r <= 30 for r in stretched):
        cautions.append("Price has fallen fast recently and may pause or bounce")
    if used is not None and used >= 0.9:
        cautions.append("The price has already moved a lot today")
    todays = sorted((e for e in events if e.get("impact") == "high" and e.get("currency") in currencies(symbol)
                     and e["time"] // DAY == today), key=lambda e: e["time"])
    if todays:
        cautions.append("Big news today. Prices may jump suddenly")
    record = bias_record(done)
    if bias == 0:
        text = "No clear direction today. Better to wait."
    else:
        text = f"The price has been moving {word.lower()} over recent days."
        if not record["proven"]:
            text += " This is not a reliable guide on its own."
    split = sessions(hours, now)
    ranged = [x for x in split if x["typicalRange"]]
    if closed:                                  # nothing is "today" while the market is shut
        used, todays, cautions = None, [], [c for c in cautions if "today" not in c.lower()]
    lean = {1: "Buyers are stronger", -1: "Sellers are stronger", 0: "Neither side is in control"}[bias]
    return {"market": "closed" if closed else "open", "price": price,
            "headline": f"Market closed. For the next session: {lean.lower()}" if closed else lean,
            "confidence": "Medium" if bias and record["proven"] and not cautions else "Low",
            "plan": plan(levels, price, adr) if price else None, "odds": odds(done, bias),
            "busiest": max(ranged, key=lambda x: x["typicalRange"]) if ranged else None,
            "symbol": symbol, "bias": word, "summary": text, "record": record, "signal": signal, "cautions": cautions,
            "typicalDayRange": adr, "rangeUsed": used, "frames": frames, "sessions": split,
            "levels": levels,
            "news": [{"name": e.get("name"), "time": e["time"]} for e in todays]}
