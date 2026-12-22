"""Historical candle backfill — the engine's and the charts' source of bars.

Why this exists: the analysis engine needs 60-80 closed bars per symbol and the
charts need history to draw anything. Live ticks alone take ~15 h (M15) to
~10 days (H4) to produce that, and the only history source (Deriv) is refused
from many hosts (HTTP 530). This service fills the candle store from several
independent providers, in a fixed priority order, and keeps it topped up:

    crypto            Kraken OHLC  ->  Yahoo chart
    FX / metals / oil Yahoo chart  ->  Twelve Data time_series (quota-guarded)

Rules: never fabricate a bar (rows with missing/invalid OHLC are dropped), bars
are UTC epoch-ms open times, the in-progress bar is kept (live ticks keep
updating it), and every outcome is counted in FeedStats and in ``coverage`` so
the UI can show exactly what data the models are standing on.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

from .base import TF_MS, FeedStats, build_headers, fetch_json

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (compatible; OMNICEE-Python/1.0)"
MIN_FULL_BARS = 250          # below this a series is "thin" and is always refilled
FETCH_GAP_S = 0.35           # politeness gap between upstream requests


def _clean(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only coherent, finite bars; dedupe by open time; sort ascending."""
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        try:
            t = int(r["time"])
            o, h, lo, c = (float(r[k]) for k in ("open", "high", "low", "close"))
            v = float(r.get("volume") or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(x) for x in (o, h, lo, c, v)) or min(o, h, lo, c, t) <= 0 or v < 0:
            continue
        # Providers occasionally round so that open/close sit a hair outside high/low.
        h, lo = max(h, o, c), min(lo, o, c)
        out[t] = {"time": t, "open": o, "high": h, "low": lo, "close": c, "volume": v}
    return [out[t] for t in sorted(out)]


def aggregate(rows: list[dict[str, Any]], tf_ms: int) -> list[dict[str, Any]]:
    """Re-bucket finer bars into ``tf_ms`` bars aligned to UTC (e.g. 60m -> H4)."""
    buckets: dict[int, dict[str, Any]] = {}
    for r in rows:
        b = (r["time"] // tf_ms) * tf_ms
        cur = buckets.get(b)
        if cur is None:
            buckets[b] = {**r, "time": b}
        else:
            cur["high"] = max(cur["high"], r["high"])
            cur["low"] = min(cur["low"], r["low"])
            cur["close"] = r["close"]
            cur["volume"] = cur.get("volume", 0.0) + r.get("volume", 0.0)
    return [buckets[b] for b in sorted(buckets)]


# ------------------------------------------------------------------ providers
async def fetch_kraken(pair: str, tf: str) -> list[dict[str, Any]]:
    interval = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}[tf]
    d = await fetch_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval={interval}",
                         timeout=20, headers=build_headers(UA))
    if d.get("error"):
        raise RuntimeError(f"kraken: {str(d['error'])[:100]}")
    result = d.get("result") or {}
    key = next((k for k in result if k != "last"), None)
    if key is None:
        raise RuntimeError("kraken: empty result")
    return _clean([{"time": int(r[0]) * 1000, "open": r[1], "high": r[2], "low": r[3],
                    "close": r[4], "volume": r[6]} for r in result[key]])


_YAHOO_RANGE = {"M5": ("5m", "5d"), "M15": ("15m", "30d"), "M30": ("30m", "30d"),
                "H1": ("60m", "90d"), "H4": ("60m", "180d"), "D1": ("1d", "2y")}


async def fetch_yahoo(ticker: str, tf: str) -> list[dict[str, Any]]:
    interval, rng = _YAHOO_RANGE[tf]
    d = await fetch_json(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker)}?interval={interval}&range={rng}",
        timeout=20, headers=build_headers(UA))
    res = ((d.get("chart") or {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        err = (d.get("chart") or {}).get("error")
        raise RuntimeError(f"yahoo: no data for {ticker} ({str(err)[:80]})")
    q = (res.get("indicators", {}).get("quote") or [{}])[0]
    rows = [{"time": int(ts) * 1000, "open": o, "high": h, "low": lo, "close": c, "volume": v}
            for ts, o, h, lo, c, v in zip(res["timestamp"], q.get("open", []), q.get("high", []),
                                          q.get("low", []), q.get("close", []), q.get("volume", []),
                                          strict=False)
            if None not in (o, h, lo, c)]
    rows = _clean(rows)
    return aggregate(rows, TF_MS["H4"]) if tf == "H4" else rows


_TD_INTERVAL = {"M5": "5min", "M15": "15min", "M30": "30min", "H1": "1h", "H4": "4h", "D1": "1day"}


def _td_time(value: Any) -> int | None:
    """'2026-12-19 10:15:00' or '2026-12-19' (UTC) -> epoch ms."""
    if not isinstance(value, str):
        return None
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d", 10)):
        try:
            return int(datetime.strptime(value[:n], fmt).replace(tzinfo=UTC).timestamp() * 1000)
        except ValueError:
            continue
    return None


async def fetch_twelvedata(pair: str, tf: str, api_key: str) -> list[dict[str, Any]]:
    # H4 is built from H1 so its bars share the UTC boundaries that live ticks use.
    interval, size = ("1h", 2000) if tf == "H4" else (_TD_INTERVAL[tf], 500)
    d = await fetch_json(
        f"https://api.twelvedata.com/time_series?symbol={quote(pair, safe='')}&interval={interval}"
        f"&outputsize={size}&timezone=UTC&apikey={api_key}", timeout=20)
    if d.get("status") == "error":
        raise RuntimeError(f"twelvedata {d.get('code')}: {str(d.get('message'))[:100]}")
    rows = []
    for v in d.get("values") or []:
        t = _td_time(v.get("datetime"))
        if t is not None:
            rows.append({"time": t, "open": v.get("open"), "high": v.get("high"),
                         "low": v.get("low"), "close": v.get("close"), "volume": v.get("volume") or 0})
    return aggregate(_clean(rows), TF_MS["H4"]) if tf == "H4" else _clean(rows)


# -------------------------------------------------------------------- service
class HistoryBackfill:
    # XAUUSD is SPOT gold. It is deliberately not filled from Yahoo's GC=F: that is the COMEX
    # future, which trades at a different price and put wrong entries and stops on the board.
    name = "history"
    KRAKEN: ClassVar[dict[str, str]] = {"BTCUSDT": "XBTUSD", "ETHUSDT": "ETHUSD"}
    YAHOO: ClassVar[dict[str, str]] = {
        "BTCUSDT": "BTC-USD", "ETHUSDT": "ETH-USD", "USOIL": "CL=F",
        "UUP": "UUP", "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "USDJPY=X"}
    TWELVE: ClassVar[dict[str, str]] = {
        "EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "XAUUSD": "XAU/USD"}

    def __init__(self, fm: Any, symbols: list[str], timeframes: list[str],
                 twelve_key: str = "", refresh_s: int = 600) -> None:
        self.fm = fm
        self.symbols = [s for s in symbols
                        if s in self.YAHOO or s in self.KRAKEN or (twelve_key and s in self.TWELVE)]
        self._retry_at: dict[tuple[str, str], float] = {}   # spares the paid quota after a failure
        self.timeframes = [t for t in timeframes if t in TF_MS and t in _YAHOO_RANGE]
        self.twelve_key = twelve_key
        self.refresh_s = max(60, refresh_s)
        self.stats = FeedStats(self.name, list(self.symbols), poll_ms=self.refresh_s * 1000)
        self.stats.enabled = bool(self.symbols and self.timeframes)
        # symbol -> tf -> {bars, source, lastBar, updatedAt, error}
        self.coverage: dict[str, dict[str, dict[str, Any]]] = {}
        self._cycle = 0

    # ---- one series ----------------------------------------------------
    def _providers(self, symbol: str, tf: str, thin: bool):
        chain = []
        if symbol in self.KRAKEN:
            chain.append(("kraken", lambda: fetch_kraken(self.KRAKEN[symbol], tf)))
        if symbol in self.YAHOO:
            chain.append(("yahoo", lambda: fetch_yahoo(self.YAHOO[symbol], tf)))
        # Twelve Data costs quota: only when a series is still thin after the free sources.
        only_source = symbol not in self.YAHOO and symbol not in self.KRAKEN
        if (thin or only_source) and self.twelve_key and symbol in self.TWELVE \
                and time.time() >= self._retry_at.get((symbol, tf), 0):
            chain.append(("twelvedata", lambda: fetch_twelvedata(self.TWELVE[symbol], tf, self.twelve_key)))
        return chain

    async def backfill_series(self, symbol: str, tf: str) -> bool:
        thin = len(self.fm.store.get(symbol, tf)) < MIN_FULL_BARS
        last_err = ""
        for source, fetch in self._providers(symbol, tf, thin):
            try:
                rows = await fetch()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_err = f"{source}: {exc}"
                self.stats.mark_error(last_err)
                await asyncio.sleep(FETCH_GAP_S)
                continue
            if len(rows) < 2:
                last_err = f"{source}: too few bars ({len(rows)})"
                continue
            await self.fm.merge_candles(symbol, tf, rows, source)
            have = self.fm.store.get(symbol, tf)
            self.coverage.setdefault(symbol, {})[tf] = {
                "bars": len(have), "source": source, "lastBar": have[-1]["time"] if have else None,
                "updatedAt": int(time.time() * 1000), "error": None}
            self.stats.mark_ok()
            return True
        if symbol not in self.YAHOO and symbol not in self.KRAKEN and last_err:
            self._retry_at[(symbol, tf)] = time.time() + 900
        self.coverage.setdefault(symbol, {})[tf] = {
            "bars": len(self.fm.store.get(symbol, tf)), "source": None, "lastBar": None,
            "updatedAt": int(time.time() * 1000), "error": last_err or "no provider available"}
        return False

    # ---- loop ----------------------------------------------------------
    def _needs_refresh(self, symbol: str, tf: str) -> bool:
        arr = self.fm.store.get(symbol, tf)
        if len(arr) < MIN_FULL_BARS:
            return True
        # Fresh enough that live ticks are keeping it current: only refresh on the slow cycle.
        return (time.time() * 1000 - arr[-1]["time"]) > TF_MS[tf] * 2 or self._cycle % 6 == 0

    async def run(self) -> None:
        if not self.stats.enabled:
            return
        while True:
            ok = fail = 0
            for symbol in self.symbols:
                for tf in self.timeframes:
                    if not self._needs_refresh(symbol, tf):
                        continue
                    try:
                        if await self.backfill_series(symbol, tf):
                            ok += 1
                        else:
                            fail += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        fail += 1
                        self.stats.mark_error(f"{symbol} {tf}: {exc}")
                    await asyncio.sleep(FETCH_GAP_S)
            log.info("history backfill cycle %d: %d series filled, %d failed", self._cycle, ok, fail)
            self._cycle += 1
            # Thin series after a failed cycle retry sooner than the normal refresh.
            thin = any(len(self.fm.store.get(s, t)) < MIN_FULL_BARS
                       for s in self.symbols for t in self.timeframes)
            await asyncio.sleep(90 if thin and fail else self.refresh_s)
