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
from feeds.quote_guard import MAX_TICK_AGE_MS, REFERENCE_SOURCES
from services.market_hours import is_open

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
    wilson,
)
from .edge import edge_report
from .outlook import guard, muted_setups, symbol_outlook

log = logging.getLogger(__name__)

HIGHER_TF = {"M5": "M15", "M15": "H1", "M30": "H4", "H1": "H4", "H4": "D1"}
TF_WEIGHT = {"M5": 0.3, "M15": 0.6, "M30": 0.8, "H1": 1.0, "H4": 1.5, "D1": 2.0}
TREND_VALUE = {"UP": 1.0, "DOWN": -1.0, "RANGE": 0.0}
MAX_CLOSED = 500
_MIN, _HOUR = 60_000, 3_600_000
# How long a setup stays on the LIVE board after it fired. Past this the entry price is old news.
# Expiry only hides the card: the call is still tracked to its stop/target/timeout for the record.
LIVE_TTL_MS = {"M5": 10 * _MIN, "M15": 30 * _MIN, "M30": 45 * _MIN, "H1": _HOUR, "H4": _HOUR, "D1": _HOUR}
DEFAULT_TTL_MS = _HOUR
LATE_AT_R = 0.5       # price already this far toward the target (in risk units): too late to enter
# Gold results recorded before this moment were measured on mixed futures and spot prices.
GOLD_CLEAN_FROM_MS = 1_797_910_532_000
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
                 interval_s: float = 8.0, db: Any = None) -> None:
        self.fm = fm
        self.db = db
        self.symbols = list(symbols)
        self.timeframes = [t for t in timeframes if t in TF_MS]
        self.emit = emit
        self.state: Any = None                              # app state: engine verdicts and calendar
        self._saved_open: frozenset[str] = frozenset()
        self.interval_s = max(2.0, interval_s)
        self.stats = FeedStats(self.name, list(self.symbols), poll_ms=int(self.interval_s * 1000))
        self.stats.enabled = bool(self.symbols and self.timeframes)
        self.reads: dict[str, dict[str, dict[str, Any]]] = {}
        self.opps: list[dict[str, Any]] = []
        self.expired = 0                                    # setups held back from the board last scan
        self._first_seen: dict[str, int] = {}               # forming setups only: id -> first sighting
        self.late = 0                                       # fresh, but price has already run
        self.updated_at = 0
        self.scan_ms = 0.0
        self._cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._last_sig: tuple[Any, ...] = ()
        self._last_emit = 0.0
        self._seen: set[str] = set()
        self.confluence: dict[str, dict[str, Any]] = {}
        self._open: dict[str, dict[str, Any]] = {}       # calls being tracked, id -> call
        self.closed: list[dict[str, Any]] = []            # resolved calls, newest first
        self._closed_ids: set[str] = set()
        self._edge_memo: tuple[tuple[Any, ...], dict[str, Any]] | None = None

    # ----------------------------------------------------------------- edge
    def edge(self) -> dict[str, Any]:
        """Which setups show an edge that survives multiple-testing correction. Memoised per bar close."""
        sig = tuple(sorted((k, c["key"]) for k, c in self._cache.items()))
        if self._edge_memo and self._edge_memo[0] == sig:
            return self._edge_memo[1]
        out = edge_report(dict(self._cache), as_of=self.updated_at)
        self._edge_memo = (sig, out)
        return out

    # -------------------------------------------------------------- helpers
    def _price(self, symbol: str, rows: list[dict[str, Any]]) -> float:
        lp = self.fm.store.last_prices.get(symbol) or {}
        px = lp.get("price")
        return float(px) if isinstance(px, (int, float)) and px > 0 else float(rows[-1]["close"])

    def _quotable(self, symbol: str, now_ms: int) -> bool:
        """May levels be shown? Not on a last-close placeholder, a daily rate or an old quote."""
        if is_open(symbol, now_ms) is False:
            return False            # a shut market gives no setups, however fresh a repeated quote looks
        lp = self.fm.store.last_prices.get(symbol)
        if not lp:
            return True
        source = lp.get("source")
        if source == "history" or source in REFERENCE_SOURCES:
            return False
        return now_ms - (lp.get("atMs") or now_ms) <= MAX_TICK_AGE_MS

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

    # ------------------------------------------------------------- lifetime
    def _stamp(self, opps: list[dict[str, Any]], now_ms: int) -> list[dict[str, Any]]:
        """Stamp when each setup fired and when it leaves the board; return the ones still live.

        A closed-candle setup is dated from that candle's close, so the age survives a restart.
        A forming one has no close yet and is dated from when the scanner first saw it.
        """
        forming: dict[str, int] = {}
        live: list[dict[str, Any]] = []
        for o in opps:
            tf = o["timeframe"]
            if o["confirmed"]:
                at = min(o["triggeredAt"] + TF_MS[tf], now_ms)
            else:
                at = forming[o["id"]] = self._first_seen.get(o["id"], now_ms)
            o["signaledAt"] = at
            o["expiresAt"] = at + LIVE_TTL_MS.get(tf, DEFAULT_TTL_MS)
            if o["expiresAt"] > now_ms:
                live.append(o)
        self._first_seen = forming
        return live

    @staticmethod
    def _late(o: dict[str, Any]) -> bool:
        risk = abs(o["entry"] - o["stop"])
        run = (o["price"] - o["entry"]) * (1 if o["direction"] == "BUY" else -1)
        return bool(risk) and run > LATE_AT_R * risk

    def _watching(self) -> list[dict[str, Any]]:
        """Open calls and where price stands on each, in risk units, newest first."""
        out = []
        for call in sorted(self._open.values(), key=lambda c: c["triggeredAt"], reverse=True)[:20]:
            px = (self.fm.store.last_prices.get(call["symbol"]) or {}).get("price")
            risk = abs(call["entry"] - call["stop"])
            d = 1 if call["direction"] == "BUY" else -1
            out.append({**{k: call[k] for k in ("id", "symbol", "timeframe", "setupLabel", "direction",
                                                "entry", "stop", "target1", "triggeredAt")},
                        "nowR": round(d * (px - call["entry"]) / risk, 2) if px and risk else None})
        return out

    # ------------------------------------------------------------ confluence
    def _confluence(self, symbol: str, opps: list[dict[str, Any]]) -> dict[str, Any]:
        """One explainable bias per market, blended from three independent views.

        50%  trend direction across timeframes (higher timeframes count more)
        20%  the statistical 12-bar forecast (probability of closing higher)
        30%  live setups, signed by direction and weighted by quality and timeframe
        """
        reads = self.reads.get(symbol, {})
        tw = sum(TF_WEIGHT.get(tf, 1.0) for tf in reads)
        trend_c = (sum(TF_WEIGHT.get(tf, 1.0) * TREND_VALUE[r["trend"]] for tf, r in reads.items()) / tw) if tw else 0.0
        fw = sum(TF_WEIGHT.get(tf, 1.0) for tf, r in reads.items() if r.get("forecast"))
        fc_c = (sum(TF_WEIGHT.get(tf, 1.0) * (r["forecast"]["probUp"] - 0.5) * 2 for tf, r in reads.items() if r.get("forecast")) / fw) if fw else 0.0
        raw = sum((1 if o["direction"] == "BUY" else -1) * o["quality"] / 100 * TF_WEIGHT.get(o["timeframe"], 1.0)
                  for o in opps if o["symbol"] == symbol and o["confirmed"])
        opp_c = max(-1.0, min(1.0, raw / 3.0))               # three strong aligned setups saturate it
        score = round(100 * (0.5 * trend_c + 0.2 * fc_c + 0.3 * opp_c))
        label = ("STRONG BUY" if score >= 55 else "BUY" if score >= 25 else "STRONG SELL" if score <= -55
                 else "SELL" if score <= -25 else "NEUTRAL")
        ups = sorted(tf for tf, r in reads.items() if r["trend"] == "UP")
        downs = sorted(tf for tf, r in reads.items() if r["trend"] == "DOWN")
        agreement = (f"{len(ups)} of {len(reads)} timeframes trending up" if len(ups) >= len(downs) and ups
                     else f"{len(downs)} of {len(reads)} timeframes trending down" if downs else "no timeframe is trending")
        return {"symbol": symbol, "score": score, "label": label, "agreement": agreement,
                "components": [{"label": "Trend across timeframes", "weightPct": 50, "value": round(trend_c * 100)},
                               {"label": "12-bar statistical forecast", "weightPct": 20, "value": round(fc_c * 100)},
                               {"label": "Live setups (quality-weighted)", "weightPct": 30, "value": round(opp_c * 100)}]}

    # ------------------------------------------------------- track record
    def _resolve(self, call: dict[str, Any], now_ms: int) -> dict[str, Any] | None:
        """Walk the candles after the signal bar; first of stop / target / timeout decides."""
        rows = self.fm.store.get(call["symbol"], call["timeframe"])
        # No signal candle in the store means the path after it is unknown (restart gap): do not guess.
        if not any(r["time"] == call["triggeredAt"] for r in rows):
            return None
        tf_ms = TF_MS[call["timeframe"]]
        d = 1 if call["direction"] == "BUY" else -1
        bars = [r for r in rows if r["time"] > call["triggeredAt"]]
        for k, r in enumerate(bars, start=1):
            if (r["low"] <= call["stop"]) if d == 1 else (r["high"] >= call["stop"]):
                return {"outcome": "loss", "r": -1.0, "bars": k}
            if (r["high"] >= call["target1"]) if d == 1 else (r["low"] <= call["target1"]):
                return {"outcome": "win", "r": RR_T1, "bars": k}
            if k >= HORIZON and r["time"] + tf_ms <= now_ms:       # mark to market at the CLOSE
                sd = abs(call["entry"] - call["stop"])
                r_mtm = max(-1.0, min(RR_T1, d * (r["close"] - call["entry"]) / sd)) if sd else 0.0
                return {"outcome": "timeout", "r": round(r_mtm, 3), "bars": k}
        return None

    def _track(self, opps: list[dict[str, Any]], now_ms: int) -> list[dict[str, Any]]:
        for o in opps:
            # Score only what a user could have taken: seen on time and not already run away. Scoring a
            # setup first seen bars later would count just the ones that had survived until then.
            takeable = o.get("ageBars", 0) <= 1 and not ("price" in o and self._late(o))
            if takeable and o["confirmed"] and o["id"] not in self._open and o["id"] not in self._closed_ids:
                self._open[o["id"]] = {k: o[k] for k in ("id", "symbol", "timeframe", "setup", "setupLabel", "direction",
                                                          "grade", "quality", "entry", "stop", "target1", "triggeredAt")} | {"firstSeen": now_ms}
        fresh: list[dict[str, Any]] = []
        for cid, call in list(self._open.items()):
            res = self._resolve(call, now_ms)
            rows = self.fm.store.get(call["symbol"], call["timeframe"])
            if res is None and rows and rows[0]["time"] > call["triggeredAt"] and len(rows) >= MIN_BARS:
                del self._open[cid]          # the signal candle has rolled out of history: unverifiable
                continue
            if res is None:
                continue
            done = {**call, **res, "closedAt": now_ms}
            del self._open[cid]
            self._closed_ids.add(cid)
            self.closed.insert(0, done)
            fresh.append(done)
        del self.closed[MAX_CLOSED:]
        return fresh

    def record(self) -> dict[str, Any]:
        """Live accountability: how the scanner's own confirmed calls actually turned out."""
        def agg(rows: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(rows)
            wins = sum(1 for r in rows if r["outcome"] == "win")
            lo, hi = wilson(wins, n)
            return {"n": n, "wins": wins, "losses": sum(1 for r in rows if r["outcome"] == "loss"),
                    "timeouts": sum(1 for r in rows if r["outcome"] == "timeout"),
                    "hitRate": round(wins / n, 4) if n else None, "ci95": [round(lo, 4), round(hi, 4)],
                    "expectancyR": round(sum(r["r"] for r in rows) / n, 3) if n else None}
        return {**agg(self.closed), "open": len(self._open),
                "muted": [f"{s.replace('_', ' ')} {tf}" for s, tf in sorted(muted_setups(self.closed))],
                "bySetup": {k: agg([r for r in self.closed if r.get("setupLabel") == k])
                            for k in sorted({r.get("setupLabel") for r in self.closed if r.get("setupLabel")})},
                "byGrade": {g: agg([r for r in self.closed if r["grade"] == g]) for g in ("A", "B", "C", "D")},
                "since": min((r["firstSeen"] for r in self.closed), default=None),
                "recent": self.closed[:12],
                "note": "Calls are tracked from the signal bar close with the same stop/target as the card. "
                        "History is kept in memory and, when MongoDB is configured, across restarts."}

    async def _persist(self, rows: list[dict[str, Any]]) -> None:
        if not rows or self.db is None:
            return
        for r in rows:
            try:
                await asyncio.to_thread(self.db.save_scan_outcome, dict(r))
            except Exception:
                log.exception("could not persist scan outcome")

    async def _restore(self) -> None:
        if self.db is None:
            return
        try:
            rows = await asyncio.to_thread(self.db.get_scan_outcomes, MAX_CLOSED)
        except Exception:
            log.exception("could not restore scan outcomes")
            return
        def mixed(c: dict[str, Any]) -> bool:
            return c.get("symbol") == "XAUUSD" and c.get("firstSeen", 0) < GOLD_CLEAN_FROM_MS

        for r in rows:
            if not mixed(r) and r.get("id") and r["id"] not in self._closed_ids and r.get("outcome") in ("win", "loss", "timeout"):
                self._closed_ids.add(r["id"])
                self.closed.append(r)
        self.closed.sort(key=lambda r: r.get("closedAt", 0), reverse=True)
        self._seen.update(self._closed_ids)
        for call in await asyncio.to_thread(self.db.get_open_calls):
            if not mixed(call) and call.get("id") and call["id"] not in self._closed_ids:
                self._open[call["id"]] = call

    def _context(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        engine, cal = getattr(self.state, "engine", None), getattr(self.state, "calendar", None)
        return dict(getattr(engine, "verdicts", None) or {}), list(cal.upcoming(100)) if cal else []

    def day_outlook(self) -> list[dict[str, Any]]:
        now = int(time.time() * 1000)
        memo = getattr(self, "_outlook", None)
        if memo and now - memo[0] < 30_000:             # one calculation serves every user
            return memo[1]
        verdicts, events = self._context()
        out = []
        for s in self.symbols:
            hours = list(self.fm.store.get(s, "H1"))
            # no price, no plan: a stale or reference quote must never drive the triggers
            usable = bool(hours) and (is_open(s, now) is False or self._quotable(s, now))
            row = symbol_outlook(s, list(self.fm.store.get(s, "D1")), hours, self.reads.get(s, {}),
                                 verdicts.get(s), events, now, self._price(s, hours) if usable else None)
            if row:
                out.append(row)
        self._outlook = (now, out) if out else None
        return out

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
            for ev in events if self._quotable(symbol, now_ms) else []:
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
        muted, (verdicts, events) = muted_setups(self.closed), self._context()
        for o in opps:
            guard(o, muted, verdicts.get(o["symbol"]), events, now_ms)
        opps.sort(key=lambda o: (-o["quality"], o["ageBars"]))
        # Track everything detected (expired or not) so the track record stays unbiased,
        # then publish only what is still fresh enough to look at.
        fresh = self._track(opps, now_ms)
        live = self._stamp(opps, now_ms)
        self.expired = len(opps) - len(live)
        on_time = [o for o in live if not self._late(o)]
        self.late = len(live) - len(on_time)
        self.opps = on_time[:80]
        self.confluence = {sym: self._confluence(sym, self.opps) for sym in self.reads}
        await self._persist(fresh)
        changed = self.db is not None and frozenset(self._open) != self._saved_open
        if changed and await asyncio.to_thread(self.db.save_open_calls, list(self._open.values())):
            self._saved_open = frozenset(self._open)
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
        await self._restore()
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
                "timeframes": self.timeframes, "opportunities": self.opps, "expired": self.expired, "late": self.late, "watching": self._watching(), "reads": compact,
                "confluence": self.confluence, "record": self.record()}

    def detail(self, symbol: str, timeframe: str) -> dict[str, Any] | None:
        read = self.reads.get(symbol, {}).get(timeframe)
        if read is None:
            return None
        return {"ok": True, "symbol": symbol, "timeframe": timeframe, "read": read,
                "opportunities": [o for o in self.opps if o["symbol"] == symbol],
                "updatedAt": self.updated_at}
