"""Keyed / extra live-data feeds: Twelve Data, StockData (REST) and Kraken (WS).

Rules shared with the rest of the feed layer:
  * never fabricate a price: a missing/invalid/non-positive value is skipped;
  * a provider with a daily request quota is polled no faster than the quota
    allows (``poll_ms_for_budget``), otherwise the key is throttled mid-day and
    the feed silently dies;
  * every failure is counted in FeedStats and reaches /feed_health; API keys
    never appear in logs (fetch_json redacts the query string).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

import websockets

from .base import Backoff, FeedStats, fetch_json, to_ms
from .rest_pollers import RestPoller, now_ms

log = logging.getLogger(__name__)

SECONDS_PER_DAY = 86_400


def poll_ms_for_budget(requests_per_poll: int, daily_budget: int, floor_ms: int) -> int:
    """Shortest interval that keeps ``requests_per_poll`` * polls/day <= budget."""
    if requests_per_poll <= 0 or daily_budget <= 0:
        return floor_ms
    return max(floor_ms, math.ceil(requests_per_poll * SECONDS_PER_DAY * 1000 / daily_budget))


def _iso_to_ms(value: Any) -> int | None:
    """ISO-8601 (naive = UTC) -> epoch ms; None when absent/unparseable."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


class TwelveDataPoller(RestPoller):
    """Twelve Data /price (batch). One credit per symbol per poll."""
    name = "twelvedata"
    MAP: ClassVar[dict[str, str]] = {
        "EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "XAUUSD": "XAU/USD",
    }

    def __init__(self, api_key: str, symbols: list[str], on_price: Any,
                 daily_budget: int = 700) -> None:
        self.symbols = [s for s in symbols if s in self.MAP]
        super().__init__(poll_ms_for_budget(len(self.symbols), daily_budget, floor_ms=8_000))
        self.api_key = api_key
        self.on_price = on_price
        self.stats.symbols = self.symbols
        self.enabled = bool(self.api_key and self.symbols)
        self._rev = {self.MAP[s]: s for s in self.symbols}

    async def run(self) -> None:
        if not self.enabled:
            return
        await super().run()

    async def poll(self) -> None:
        pairs = ",".join(self.MAP[s] for s in self.symbols)
        d = await fetch_json(
            f"https://api.twelvedata.com/price?symbol={quote(pairs, safe=',')}&apikey={self.api_key}",
            timeout=15)
        if not isinstance(d, dict):
            raise RuntimeError("twelvedata: unexpected response shape")
        # Whole-request failure (bad key, quota): {"code": 401|429, "message": ..., "status": "error"}
        if d.get("status") == "error" and "code" in d:
            raise RuntimeError(f"twelvedata {d.get('code')}: {str(d.get('message'))[:120]}")
        if "price" in d and len(self.symbols) == 1:  # single symbol is not keyed by name
            d = {self.MAP[self.symbols[0]]: d}
        ts = now_ms()
        got = 0
        for pair, sym in self._rev.items():
            row = d.get(pair)
            if not isinstance(row, dict) or row.get("status") == "error":
                self.stats.mark_error(f"twelvedata {pair}: {str((row or {}).get('message'))[:80]}")
                continue
            try:
                price = float(row.get("price"))
            except (TypeError, ValueError):
                continue
            if price > 0 and math.isfinite(price):
                got += 1
                await self.on_price(sym, price, self.name, ts_ms=ts)
        if got:
            self.stats.mark_ok()


class StockDataPoller(RestPoller):
    """StockData.org US-equity/ETF quotes (reference source; free plan ~100 req/day)."""
    name = "stockdata"
    MAP: ClassVar[dict[str, str]] = {"UUP": "UUP"}

    def __init__(self, api_token: str, symbols: list[str], on_price: Any,
                 daily_budget: int = 90) -> None:
        self.symbols = [s for s in symbols if s in self.MAP]
        # One request returns every symbol, so the cost per poll is 1.
        super().__init__(poll_ms_for_budget(1, daily_budget, floor_ms=60_000))
        self.api_token = api_token
        self.on_price = on_price
        self.stats.symbols = self.symbols
        self.enabled = bool(self.api_token and self.symbols)

    async def run(self) -> None:
        if not self.enabled:
            return
        await super().run()

    async def poll(self) -> None:
        syms = ",".join(self.MAP[s] for s in self.symbols)
        d = await fetch_json(
            f"https://api.stockdata.org/v1/data/quote?symbols={quote(syms, safe=',')}&api_token={self.api_token}",
            timeout=15)
        rows = d.get("data") if isinstance(d, dict) else None
        if not isinstance(rows, list):
            raise RuntimeError(f"stockdata: no data ({str((d or {}).get('error'))[:100]})")
        rev = {v: k for k, v in self.MAP.items()}
        got = 0
        for row in rows:
            sym = rev.get(str(row.get("ticker", "")).upper())
            try:
                price = float(row.get("price"))
            except (TypeError, ValueError):
                continue
            # Use the quote's own trade time. Without it a closed market's last
            # close would be stamped "now" and look live, so skip instead.
            ts = _iso_to_ms(row.get("last_trade_time"))
            if sym and price > 0 and math.isfinite(price) and ts:
                got += 1
                chg = row.get("day_change")
                await self.on_price(sym, price, self.name,
                                    change=float(chg) if isinstance(chg, (int, float)) else None, ts_ms=ts)
        if got:
            self.stats.mark_ok()


class KrakenFeed:
    """Kraken public WebSocket v2 ``ticker`` channel. No API key is needed for
    market data (a trading key would only add risk and is deliberately unused)."""
    name = "kraken"
    URL = "wss://ws.kraken.com/v2"
    MAP: ClassVar[dict[str, str]] = {"BTCUSDT": "BTC/USD", "ETHUSDT": "ETH/USD"}
    SILENCE_S = 30.0  # Kraken sends a heartbeat ~1/s; this long means the pipe is dead

    def __init__(self, symbols: list[str], on_price: Any, url: str | None = None) -> None:
        self.map = {s: self.MAP[s] for s in symbols if s in self.MAP}
        self.rev = {v: k for k, v in self.map.items()}
        self.on_price = on_price
        self.url = url or self.URL
        self.stats = FeedStats(self.name, list(self.map.values()), poll_ms=0)
        self.stats.enabled = bool(self.map)

    async def run(self) -> None:
        if not self.map:
            return
        backoff = Backoff(initial=1.0, factor=1.6, cap=60.0)
        while True:
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=20,
                                              max_size=2**20) as ws:
                    await ws.send(json.dumps({"method": "subscribe",
                                              "params": {"channel": "ticker", "symbol": list(self.rev)}}))
                    log.info("kraken connected")
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=self.SILENCE_S)
                        if await self._handle(raw):
                            backoff.reset()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.mark_error(f"{type(exc).__name__}: {exc}")
                await asyncio.sleep(backoff.next())

    async def _handle(self, raw: Any) -> bool:
        """Process one frame. True when it carried at least one valid tick."""
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            return False
        if not isinstance(msg, dict):
            return False
        if msg.get("method") == "subscribe" and msg.get("success") is False:
            self.stats.mark_error(f"kraken subscribe rejected: {str(msg.get('error'))[:120]}")
            return False
        if msg.get("channel") != "ticker" or msg.get("type") not in ("snapshot", "update"):
            return False
        ok = False
        for row in msg.get("data") or []:
            sym = self.rev.get(row.get("symbol"))
            try:
                price = float(row.get("last"))
            except (TypeError, ValueError):
                continue
            if not sym or not math.isfinite(price) or price <= 0:
                continue
            bid, ask = row.get("bid"), row.get("ask")
            change = row.get("change_pct")
            self.stats.mark_ok()
            ok = True
            await self.on_price(
                sym, price, self.name,
                bid=float(bid) if isinstance(bid, (int, float)) else None,
                ask=float(ask) if isinstance(ask, (int, float)) else None,
                change=float(change) if isinstance(change, (int, float)) else None,
                ts_ms=_iso_to_ms(row.get("timestamp")) or to_ms(now_ms()))
        return ok
