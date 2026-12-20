"""Candle backfill: provider parsing, fallback order, live-bar-preserving merge."""

from __future__ import annotations

import asyncio

import feeds.history as hist
from feeds.history import HistoryBackfill, aggregate
from feeds.manager import CandleStore

H = 3_600_000


def _bars(n, start=1_700_000_000_000, step=H, base=100.0):
    return [{"time": start + i * step, "open": base + i, "high": base + i + 1, "low": base + i - 1,
             "close": base + i + 0.5, "volume": 10} for i in range(n)]


class _FM:
    def __init__(self):
        self.store = CandleStore()
        self.events = []

    async def merge_candles(self, symbol, tf, candles, source):
        n = self.store.merge(symbol, tf, [{**c, "source": source, "isClosed": True} for c in candles])
        self.events.append((symbol, tf, n, source))
        return n


def test_store_merge_keeps_live_bar_and_fills_history():
    st = CandleStore()
    t = 1_700_000_000_000
    # live process started mid-bar: only saw part of the newest bar
    st.stores = {"EURUSD": {"H1": [{"time": t + 59 * H, "open": 160.0, "high": 160.5, "low": 159.9,
                                    "close": 160.2, "volume": 0.0, "source": "finnhub", "isClosed": True}]}}
    hist_rows = _bars(60, start=t)
    n = st.merge("EURUSD", "H1", hist_rows)
    rows = st.get("EURUSD", "H1")
    assert n == 60 and rows[0]["time"] == t
    newest = rows[-1]
    assert newest["close"] == 160.2                      # live close wins
    assert newest["open"] == hist_rows[-1]["open"]       # history's open adopted
    assert newest["high"] >= hist_rows[-1]["high"] and newest["low"] <= 159.9


def test_aggregate_hourly_into_h4_buckets():
    rows = _bars(8, start=0)  # 8 hourly bars from epoch -> two 4h bars
    out = aggregate(rows, 4 * H)
    assert [r["time"] for r in out] == [0, 4 * H]
    assert out[0]["open"] == rows[0]["open"] and out[0]["close"] == rows[3]["close"]
    assert out[0]["high"] == max(r["high"] for r in rows[:4])


def test_kraken_parsing_and_bad_rows(monkeypatch):
    async def fake(url, **_):
        assert "pair=XBTUSD" in url and "interval=15" in url
        return {"error": [], "result": {"XXBTZUSD": [
            [1_700_000_000, "100", "101", "99", "100.5", "100.2", "3.5", 10],
            [1_700_000_900, "100.5", "100.4", "99", "100", "100", "1", 1],   # high < open: repaired
            [1_700_001_800, "nan", "1", "1", "1", "1", "1", 1],              # invalid: dropped
        ], "last": 1}}
    monkeypatch.setattr(hist, "fetch_json", fake)
    rows = asyncio.run(hist.fetch_kraken("XBTUSD", "M15"))
    assert len(rows) == 2 and rows[1]["high"] >= rows[1]["open"]


def test_yahoo_skips_null_bars(monkeypatch):
    async def fake(url, **_):
        return {"chart": {"result": [{"timestamp": [1_700_000_000, 1_700_000_900, 1_700_001_800],
                                      "indicators": {"quote": [{"open": [1, None, 3], "high": [2, None, 4],
                                                               "low": [0.5, None, 2.5], "close": [1.5, None, 3.5],
                                                               "volume": [5, None, 6]}]}}]}}
    monkeypatch.setattr(hist, "fetch_json", fake)
    rows = asyncio.run(hist.fetch_yahoo("GC=F", "M15"))
    assert [r["close"] for r in rows] == [1.5, 3.5]


def test_fallback_to_next_provider_and_coverage(monkeypatch):
    calls = []

    async def kraken_down(pair, tf):
        calls.append("kraken")
        raise RuntimeError("HTTP 451")

    async def yahoo_ok(ticker, tf):
        calls.append("yahoo")
        return _bars(300)

    monkeypatch.setattr(hist, "fetch_kraken", kraken_down)
    monkeypatch.setattr(hist, "fetch_yahoo", yahoo_ok)
    monkeypatch.setattr(hist, "FETCH_GAP_S", 0)
    fm = _FM()
    svc = HistoryBackfill(fm, ["BTCUSDT"], ["H1"])
    assert asyncio.run(svc.backfill_series("BTCUSDT", "H1")) is True
    assert calls == ["kraken", "yahoo"]
    cov = svc.coverage["BTCUSDT"]["H1"]
    assert cov["bars"] == 300 and cov["source"] == "yahoo" and cov["error"] is None


def test_all_providers_failing_is_reported_not_hidden(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(hist, "fetch_yahoo", boom)
    monkeypatch.setattr(hist, "FETCH_GAP_S", 0)
    svc = HistoryBackfill(_FM(), ["EURUSD"], ["H1"])
    assert asyncio.run(svc.backfill_series("EURUSD", "H1")) is False
    assert svc.coverage["EURUSD"]["H1"]["error"] and svc.stats.errors >= 1


def test_twelvedata_only_used_when_series_is_thin(monkeypatch):
    seen = []

    async def yahoo_fail(*a, **k):
        raise RuntimeError("blocked")

    async def td(pair, tf, key):
        seen.append(pair)
        return _bars(300)

    monkeypatch.setattr(hist, "fetch_yahoo", yahoo_fail)
    monkeypatch.setattr(hist, "fetch_twelvedata", td)
    monkeypatch.setattr(hist, "FETCH_GAP_S", 0)
    fm = _FM()
    svc = HistoryBackfill(fm, ["EURUSD"], ["H1"], twelve_key="K")
    assert asyncio.run(svc.backfill_series("EURUSD", "H1")) is True and seen == ["EUR/USD"]
    seen.clear()  # now the series is full -> no paid fallback
    assert asyncio.run(svc.backfill_series("EURUSD", "H1")) is False and seen == []


def test_td_datetime_parsing():
    assert hist._td_time("2026-12-19 10:15:00") == 1_797_675_300_000
    assert hist._td_time("2026-12-19") == 1_797_638_400_000
    assert hist._td_time(None) is None
