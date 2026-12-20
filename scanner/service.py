"""Live chart scanner: continuously reads every (symbol, timeframe) candle series.

Cadence: every ``interval_s`` the live bar of each series is re-read (cheap, ~ms) and any
setup that fired in the last few bars is checked against the current price. The heavy
historical study (event outcomes, baseline, level reaction, forward-return law) is cached
and recomputed only when a new bar CLOSES. Results are exposed over REST and pushed over
the socket as ``scanner_update``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from feeds.base import TF_MS, FeedStats

from .core import (
    HORIZON,
    MIN_BARS,
    RR_T1,
    SETUP_LABELS,
    STOP_ATR,
    Ctx,
    chart_read,
    detect_live,
    study_series,
    summarize,
)

log = logging.getLogger(__name__)

HIGHER_TF = {"M5": "M15", "M15": "H1", "M30": "H4", "H1": "H4", "H4": "D1"}
VERDICT_POINTS = {"supportive": 25, "mixed": 10, "insufficient": 0, "unsupported": -20}


def _scan_one(rows: list[dict[str, Any]], closed_rows: list[dict[str, Any]], cached: dict[str, Any] | None,
              tf_ms: int, now_ms: int, price: float) -> tuple[dict[str, Any], dict[str, Any], list[Any]]:
    """Thread-safe unit of work: (study, read, events) for one series. Pure."""
    key = (closed_rows[-1]["time"], len(closed_rows))
    if cached is None or cached["key"] != key:
        study = study_series(Ctx(closed_rows))
        cached = {"key": key, "study": study}
    ctx = Ctx(rows)
    return cached, chart_read(ctx, cached["study"], price), detect_live(ctx, tf_ms, now_ms)


class ChartScanner:
    name = "scanner"

    def __init__(self, fm: Any, symbols: list[str], timeframes: list[str], emit: Any,
                 interval_s: float = 8.0) -> None:
        self.fm = fm
        self.symbols = list(symbols)
        self.timeframes = [t for t in timeframes if t in TF_MS]
        self.emit = emit
        self.interval_s = max(2.0, interval_s)
        self.stats = FeedStats(self.name, list(self.symbols), poll_ms=int(self.interval_s * 1000))
        self.stats.enabled = bool(self.symbols and self.timeframes)
        self.reads: dict[str, dict[str, dict[str, Any]]] = {}
        self.opps: list[dict[str, Any]] = []
        self.updated_at = 0
        self.scan_ms = 0.0
        self._cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._last_sig: tuple[Any, ...] = ()
        self._last_emit = 0.0
        self._seen: set[str] = set()

    # -------------------------------------------------------------- helpers
    def _price(self, symbol: str, rows: list[dict[str, Any]]) -> float:
        lp = self.fm.store.last_prices.get(symbol) or {}
        px = lp.get("price")
        return float(px) if isinstance(px, (int, float)) and px > 0 else float(rows[-1]["close"])

    def _pool(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Pool outcomes of the same setup across ALL symbols per timeframe (bigger samples)."""
        buckets: dict[tuple[str, str], list[float]] = {}
        bases: dict[tuple[str, str], list[float]] = {}
        for (_, tf), c in self._cache.items():
            st = c["study"]
            for k, rs in st["events"].items():
                buckets.setdefault((tf, k), []).extend(rs)
            for d, rs in st["base"].items():
                bases.setdefault((tf, d), []).extend(rs)
        return {(tf, k): summarize(rs, bases.get((tf, k[-1]), [])) for (tf, k), rs in buckets.items()}

    def _quality(self, ev: Any, tf: str, symbol: str, verdict: str, read: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
        parts = [("Base", 45)]
        parts.append((f"Historical evidence: {verdict}", VERDICT_POINTS[verdict]))
        htf = HIGHER_TF.get(tf)
        htf_trend = (self.reads.get(symbol, {}).get(htf) or {}).get("trend") if htf else None
        want = "UP" if ev.direction == 1 else "DOWN"
        opposite = "DOWN" if ev.direction == 1 else "UP"
        if htf_trend == want:
            parts.append((f"{htf} trend agrees", 10))
        elif htf_trend == opposite:
            parts.append((f"{htf} trend opposes", -12))
        if read["trend"] == want and ev.setup != "exhaustion_reversal":
            parts.append(("Trades with the local trend", 5))
        parts.append(("Candle closed" if ev.confirmed else "Bar still forming", 5 if ev.confirmed else -5))
        if ev.age > 2:
            parts.append((f"Signal is {ev.age} bars old", -2 * (ev.age - 2)))
        path_levels = read["resistances"] if ev.direction == 1 else read["supports"]
        if any(lv["touches"] >= 3 and lv["distAtr"] is not None and lv["distAtr"] < STOP_ATR * RR_T1 for lv in path_levels[:1]):
            parts.append(("Strong level sits before the target", -8))
        score = max(0, min(100, sum(p for _, p in parts)))
        return score, [{"label": a, "points": b} for a, b in parts]

    # ------------------------------------------------------------------ scan
    async def scan_once(self) -> None:
        t0 = time.time()
        now_ms = int(t0 * 1000)
        raw: list[tuple[str, str, Any, dict[str, Any]]] = []
        for symbol in self.symbols:
            for tf in self.timeframes:
                src = self.fm.store.get(symbol, tf)
                if len(src) < MIN_BARS:
                    continue
                rows = [dict(r) for r in src]            # snapshot on the loop thread
                tf_ms = TF_MS[tf]
                partial = rows[-1]["time"] + tf_ms > now_ms
                closed = rows[:-1] if partial else rows
                if len(closed) < MIN_BARS - 1:
                    continue
                try:
                    cached, read, events = await asyncio.to_thread(
                        _scan_one, rows, closed, self._cache.get((symbol, tf)), tf_ms, now_ms,
                        self._price(symbol, rows))
                except Exception as exc:
                    self.stats.mark_error(f"{symbol} {tf}: {exc}")
                    log.exception("scan failed for %s %s", symbol, tf)
                    continue
                self._cache[(symbol, tf)] = cached
                self.reads.setdefault(symbol, {})[tf] = read
                raw.append((symbol, tf, events, read))
        pool = self._pool()
        opps: list[dict[str, Any]] = []
        for symbol, tf, events, read in raw:
            study = self._cache[(symbol, tf)]["study"]
            for ev in events:
                key = f"{ev.setup}:{'L' if ev.direction == 1 else 'S'}"
                sym_stats = summarize(study["events"].get(key, []), study["base"]["L" if ev.direction == 1 else "S"])
                pool_stats = pool.get((tf, key)) or summarize([], [])
                use_symbol = sym_stats["n"] >= 15
                basis = sym_stats if use_symbol else pool_stats
                score, breakdown = self._quality(ev, tf, symbol, basis["verdict"], read)
                side = "BUY" if ev.direction == 1 else "SELL"
                opps.append({
                    "id": f"{symbol}:{tf}:{ev.setup}:{side}:{ev.time}", "symbol": symbol, "timeframe": tf,
                    "setup": ev.setup, "setupLabel": SETUP_LABELS[ev.setup], "direction": side,
                    "headline": f"{SETUP_LABELS[ev.setup]} — {side} {symbol} {tf}",
                    "entry": round(ev.entry, 6), "stop": round(ev.stop, 6), "target1": round(ev.t1, 6),
                    "target2": round(ev.t2, 6), "riskReward": RR_T1, "atr": round(ev.atr, 6),
                    "confirmed": ev.confirmed, "ageBars": ev.age, "triggeredAt": ev.time,
                    "reasons": ev.reasons,
                    "evidence": {"basis": "symbol" if use_symbol else "pooled", "symbol": sym_stats,
                                 "pooled": pool_stats,
                                 "tradeDefinition": f"entry at signal close, stop {STOP_ATR} ATR, target {RR_T1}R, "
                                                    f"exit after {HORIZON} bars; stop assumed first if both hit in one bar"},
                    "verdict": basis["verdict"], "quality": score,
                    "grade": "A" if score >= 75 else "B" if score >= 60 else "C" if score >= 45 else "D",
                    "scoreBreakdown": breakdown, "price": read["price"],
                    "trend": read["trend"], "forecast": read["forecast"],
                })
        opps.sort(key=lambda o: (-o["quality"], o["ageBars"]))
        self.opps = opps[:80]
        self.updated_at = now_ms
        self.scan_ms = round((time.time() - t0) * 1000, 1)
        self.stats.mark_ok()
        await self._publish()

    async def _publish(self) -> None:
        sig = tuple((o["id"], o["grade"], o["confirmed"]) for o in self.opps)
        now = time.time()
        if sig == self._last_sig and now - self._last_emit < 15:
            return
        new_ids = [o["id"] for o in self.opps if o["id"] not in self._seen]
        self._seen.update(o["id"] for o in self.opps)
        self._last_sig, self._last_emit = sig, now
        await self.emit("scanner_update", {
            "updatedAt": self.updated_at, "count": len(self.opps), "newIds": new_ids,
            "opportunities": self.opps[:25]})

    async def run(self) -> None:
        if not self.stats.enabled:
            return
        while True:
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.mark_error(f"scan cycle: {exc}")
                log.exception("scanner cycle failed")
            await asyncio.sleep(self.interval_s)

    # ------------------------------------------------------------------- API
    def snapshot(self) -> dict[str, Any]:
        compact = {s: {tf: {k: r[k] for k in ("price", "trend", "rsi", "squeeze", "lastCandle", "atrPct")}
                       | {"nearestSupport": (r["supports"][:1] or [None])[0],
                          "nearestResistance": (r["resistances"][:1] or [None])[0],
                          "probUp": (r["forecast"] or {}).get("probUp")}
                       for tf, r in tfs.items()} for s, tfs in self.reads.items()}
        return {"ok": True, "updatedAt": self.updated_at, "scanMs": self.scan_ms,
                "seriesScanned": sum(len(v) for v in self.reads.values()),
                "timeframes": self.timeframes, "opportunities": self.opps, "reads": compact}

    def detail(self, symbol: str, timeframe: str) -> dict[str, Any] | None:
        read = self.reads.get(symbol, {}).get(timeframe)
        if read is None:
            return None
        return {"ok": True, "symbol": symbol, "timeframe": timeframe, "read": read,
                "opportunities": [o for o in self.opps if o["symbol"] == symbol],
                "updatedAt": self.updated_at}
