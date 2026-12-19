"""Twelve Data / StockData / Kraken feeds: parsing, quota pacing, no fabricated prices."""

from __future__ import annotations

import asyncio
import json

import pytest

import feeds.premium_feeds as pf
from feeds.base import fetch_json
from feeds.premium_feeds import KrakenFeed, StockDataPoller, TwelveDataPoller, poll_ms_for_budget


class _Sink:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    async def __call__(self, sym, price, source, **kw):
        self.rows.append((sym, price, source, kw))


def _patch_fetch(monkeypatch, payload):
    seen: list[str] = []

    async def fake(url, **_):
        seen.append(url)
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(pf, "fetch_json", fake)
    return seen


def test_poll_interval_respects_the_daily_quota():
    # 4 symbols * 86400 s / 700 req/day = 493.7 s
    assert poll_ms_for_budget(4, 700, floor_ms=8_000) == 493_715
    assert poll_ms_for_budget(1, 10**9, floor_ms=8_000) == 8_000  # floor wins


def test_twelvedata_batch_parses_and_skips_bad_rows(monkeypatch):
    seen = _patch_fetch(monkeypatch, {
        "EUR/USD": {"price": "1.08512"},
        "GBP/USD": {"code": 400, "message": "bad symbol", "status": "error"},
        "USD/JPY": {"price": "0"},          # non-positive: never fabricated
        "XAU/USD": {"price": "2650.4"},
    })
    sink = _Sink()
    feed = TwelveDataPoller("KEY", ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSDT"], sink)
    asyncio.run(feed.poll())
    assert [(r[0], r[1], r[2]) for r in sink.rows] == [
        ("EURUSD", 1.08512, "twelvedata"), ("XAUUSD", 2650.4, "twelvedata")]
    assert "apikey=KEY" in seen[0] and "BTC" not in seen[0]  # unsupported symbol not requested
    assert feed.stats.errors == 1 and feed.stats.last_ok_ms > 0


def test_twelvedata_whole_request_error_raises(monkeypatch):
    _patch_fetch(monkeypatch, {"code": 429, "message": "run out of API credits", "status": "error"})
    feed = TwelveDataPoller("KEY", ["EURUSD"], _Sink())
    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(feed.poll())


def test_twelvedata_single_symbol_unkeyed_response(monkeypatch):
    _patch_fetch(monkeypatch, {"price": "150.25"})
    sink = _Sink()
    asyncio.run(TwelveDataPoller("KEY", ["USDJPY"], sink).poll())
    assert sink.rows[0][:3] == ("USDJPY", 150.25, "twelvedata")


def test_feeds_without_key_or_symbols_stay_disabled():
    assert TwelveDataPoller("", ["EURUSD"], _Sink()).enabled is False
    assert TwelveDataPoller("K", ["BTCUSDT"], _Sink()).enabled is False
    assert StockDataPoller("", ["UUP"], _Sink()).enabled is False
    assert KrakenFeed(["EURUSD"], _Sink()).stats.enabled is False


def test_stockdata_uses_quote_time_and_never_stamps_now(monkeypatch):
    _patch_fetch(monkeypatch, {"data": [
        {"ticker": "UUP", "price": 28.41, "day_change": 0.12, "last_trade_time": "2026-12-18T21:00:00.000000"},
        {"ticker": "UUP", "price": 28.5, "last_trade_time": None},   # no trade time: skipped
    ]})
    sink = _Sink()
    asyncio.run(StockDataPoller("TOK", ["UUP"], sink).poll())
    assert len(sink.rows) == 1
    sym, price, source, kw = sink.rows[0]
    assert (sym, price, source) == ("UUP", 28.41, "stockdata")
    assert kw["ts_ms"] == 1_797_627_600_000  # 2026-12-18T21:00:00Z


def test_stockdata_error_payload_raises(monkeypatch):
    _patch_fetch(monkeypatch, {"error": {"code": "invalid_api_token"}})
    with pytest.raises(RuntimeError):
        asyncio.run(StockDataPoller("TOK", ["UUP"], _Sink()).poll())


def test_kraken_ticker_frames():
    sink = _Sink()
    feed = KrakenFeed(["BTCUSDT", "ETHUSDT", "XAUUSD"], sink)
    frame = json.dumps({"channel": "ticker", "type": "update", "data": [
        {"symbol": "BTC/USD", "last": 97000.5, "bid": 97000.0, "ask": 97001.0, "change_pct": 1.2,
         "timestamp": "2026-12-19T10:00:00.000000Z"},
        {"symbol": "ETH/USD", "last": -1},          # invalid
        {"symbol": "DOGE/USD", "last": 0.4},        # not ours
    ]})
    assert asyncio.run(feed._handle(frame)) is True
    assert [(r[0], r[1], r[2]) for r in sink.rows] == [("BTCUSDT", 97000.5, "kraken")]
    assert sink.rows[0][3]["bid"] == 97000.0
    # heartbeats / garbage / subscribe failures are not ticks
    assert asyncio.run(feed._handle(json.dumps({"channel": "heartbeat"}))) is False
    assert asyncio.run(feed._handle("not json")) is False
    n_err = feed.stats.errors
    assert asyncio.run(feed._handle(json.dumps(
        {"method": "subscribe", "success": False, "error": "Currency pair not supported"}))) is False
    assert feed.stats.errors == n_err + 1


def test_fetch_json_error_hides_key_and_html(monkeypatch):
    import httpx

    class _R:
        status_code = 403
        text = '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">\n<HTML><HEAD>'

    class _C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url): return _R()

    monkeypatch.setattr(httpx, "AsyncClient", _C)
    with pytest.raises(RuntimeError) as e:
        asyncio.run(fetch_json("https://x.example/scan?apikey=SECRET123"))
    msg = str(e.value)
    assert "SECRET123" not in msg and "<" not in msg and "\n" not in msg and "403" in msg
