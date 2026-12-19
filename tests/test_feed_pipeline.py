"""Price ingestion end to end (FeedManager + pollers): bad ticks must never reach
the live price or the candles."""

from __future__ import annotations

import asyncio
import time

import pytest

from config import Settings
from feeds import rest_pollers
from feeds.api_vault import CATALOG
from feeds.manager import FeedManager
from feeds.rest_pollers import YahooQuotePoller
from feeds.ws_feeds import FinnhubWS
from services.bus import EventBus


@pytest.fixture
def fm():
    async def emit(*_a, **_k):
        return None
    return FeedManager(Settings(NODE_ENV="test"), EventBus(), emit)


def now_ms() -> int:
    return int(time.time() * 1000)


def bar(fm, symbol="EURUSD"):
    """Latest bar of the smallest configured timeframe."""
    return fm.store.get(symbol, fm.cfg.timeframes[0])[-1]


def age_incumbent(fm, symbol, ms):
    """Make the current price look `ms` old, as if its source had gone quiet for a while.
    (Inside the 10 s rank-hold a lower-ranked tick is dropped by the older rule first.)"""
    fm.store.last_prices[symbol]["atMs"] -= ms


def feed(fm, *ticks):
    async def go():
        for t in ticks:
            await fm.on_price(*t[:3], **(t[3] if len(t) > 3 else {}))
    asyncio.run(go())


# ----------------------------------------------------------------- candles
def test_reference_rate_does_not_pollute_the_live_price_or_candles(fm):
    feed(fm, ("EURUSD", 1.1000, "deriv"))
    age_incumbent(fm, "EURUSD", 30_000)
    feed(fm, ("EURUSD", 1.0990, "frankfurter"))
    assert fm.store.last_prices["EURUSD"]["price"] == 1.1000
    assert fm.store.last_prices["EURUSD"]["source"] == "deriv"
    assert bar(fm)["low"] == 1.1000 and bar(fm)["close"] == 1.1000
    assert fm.guard.snapshot()["byReason"] == {"reference_fallback": 1}


def test_a_different_instrument_from_a_secondary_source_never_enters_a_candle(fm):
    # e.g. an ETF quoted under the crude-oil symbol, or a bad print.
    feed(fm, ("USOIL", 70.0, "tradingview"))
    age_incumbent(fm, "USOIL", 30_000)
    feed(fm, ("USOIL", 78.0, "yahoo", {"ts_ms": now_ms()}))
    c = bar(fm, "USOIL")
    assert c["high"] == 70.0 and c["close"] == 70.0
    assert fm.store.last_prices["USOIL"]["source"] == "tradingview"
    assert fm.guard.total_rejected() == 1


def test_a_genuine_fast_move_from_the_incumbent_source_is_not_blocked(fm):
    feed(fm, ("BTCUSDT", 60_000.0, "binance"), ("BTCUSDT", 55_000.0, "binance"))
    assert fm.store.last_prices["BTCUSDT"]["price"] == 55_000.0
    assert bar(fm, "BTCUSDT")["low"] == 55_000.0 and fm.guard.total_rejected() == 0


def test_closed_market_quote_with_old_market_time_is_not_treated_as_live(fm):
    friday_close = now_ms() - 2 * 86_400_000
    feed(fm, ("XAUUSD", 3000.0, "yahoo", {"ts_ms": friday_close}))
    assert "XAUUSD" not in fm.store.last_prices and fm.store.get("XAUUSD", "M1") == []
    assert fm.guard.snapshot()["byReason"] == {"stale_tick": 1}


def test_fresh_quote_with_market_time_is_accepted_when_nothing_else_exists(fm):
    feed(fm, ("XAUUSD", 3000.0, "yahoo", {"ts_ms": now_ms() - 5_000}))
    assert fm.store.last_prices["XAUUSD"]["source"] == "yahoo"


def test_when_the_incumbent_goes_quiet_a_secondary_source_takes_over(fm):
    fm.store.last_prices["EURUSD"] = {"symbol": "EURUSD", "price": 1.1, "source": "deriv",
                                      "atMs": now_ms() - 120_000, "ts": now_ms() - 120_000}
    feed(fm, ("EURUSD", 1.2, "yahoo", {"ts_ms": now_ms()}))      # +9 %, but the incumbent is dead
    assert fm.store.last_prices["EURUSD"]["price"] == 1.2


def test_existing_rank_hold_still_protects_a_fresh_higher_ranked_quote(fm):
    feed(fm, ("EURUSD", 1.1000, "mt5_ea"), ("EURUSD", 1.1001, "biquote"))
    assert fm.store.last_prices["EURUSD"]["source"] == "mt5_ea"
    assert fm.guard.total_rejected() == 0          # handled by the rank rule, not the guard


@pytest.mark.parametrize("bad", [0, -1.0, float("nan")])
def test_invalid_prices_are_still_dropped_silently(fm, bad):
    feed(fm, ("EURUSD", bad, "deriv"))
    assert "EURUSD" not in fm.store.last_prices


def test_health_report_exposes_what_the_guard_rejected(fm):
    feed(fm, ("EURUSD", 1.1, "deriv"))
    age_incumbent(fm, "EURUSD", 30_000)
    feed(fm, ("EURUSD", 1.0, "frankfurter"))
    rep = asyncio.run(fm.health_report())
    assert rep["summary"]["quotesRejected"] == 1
    assert rep["quoteGuard"]["detail"][0]["reason"] == "reference_fallback"


# ------------------------------------------------------------ Yahoo poller
def _yahoo(monkeypatch, meta):
    async def fake_fetch(*_a, **_k):
        return {"chart": {"result": [{"meta": meta}]}}
    monkeypatch.setattr(rest_pollers, "fetch_json", fake_fetch)
    calls: list[tuple] = []

    async def on_price(*a, **k):
        calls.append((a, k))
    p = YahooQuotePoller(["XAUUSD"], on_price, poll_ms=5000)
    asyncio.run(p.poll())
    return p, calls


def test_yahoo_passes_the_quotes_own_market_time(monkeypatch):
    t = int(time.time()) - 3
    _, calls = _yahoo(monkeypatch, {"regularMarketPrice": 3000.5, "regularMarketTime": t,
                                    "chartPreviousClose": 2990})
    assert len(calls) == 1 and calls[0][1]["ts_ms"] == t * 1000


def test_yahoo_quote_without_a_market_timestamp_is_not_published(monkeypatch):
    p, calls = _yahoo(monkeypatch, {"regularMarketPrice": 3000.5})
    assert calls == [] and p.stats.errors == 1


# ---------------------------------------------------------- source mapping
def test_usoil_is_not_sourced_from_the_uso_etf():
    ws = FinnhubWS("key", ["USOIL", "UUP", "EURUSD"], lambda *a, **k: None)
    assert "USO" not in ws.map and ws.map["UUP"] == "UUP" and ws.map["OANDA:EUR_USD"] == "EURUSD"


def test_the_broken_fred_poller_is_gone_and_not_advertised_as_integrated():
    assert not hasattr(rest_pollers, "FredPoller")
    fred = next(v for v in CATALOG if v["id"] == "fred")
    assert fred["integrated"] is False


def test_market_rows_carry_server_tick_time(fm):
    """The UI judges staleness from this; without it a frozen price re-polled every few
    seconds looks fresh forever."""
    before = now_ms()
    feed(fm, ("EURUSD", 1.0851, "mt5_ea"))
    rows = fm.resolved_market_rows(["EURUSD"])
    assert rows and rows[0]["atMs"] >= before
