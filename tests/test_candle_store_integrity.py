"""Only valid, unique, finite market data may enter the candle store.

Found in audit: ``NaN``/``inf`` passed the store's comparisons (every comparison
with NaN is False) and an ``inf`` price became the live quote and opened candles
at infinity; ``seed`` kept duplicate timestamps, which made every analysis of
that series fail until the duplicate aged out of the window.
"""

import asyncio
import math
from types import SimpleNamespace

import pytest

from config import get_settings
from contracts.market import Series
from feeds.manager import CandleStore, FeedManager
from orchestrator.engine import Orchestrator
from services.bus import EventBus

NAN, INF = math.nan, math.inf


def bar(i, **over):
    row = {"time": 1_000_000 + i * 900_000, "open": 100.0 + i * 0.1, "high": 101.0 + i * 0.1,
           "low": 99.0 + i * 0.1, "close": 100.5 + i * 0.1, "volume": 1.0}
    row.update(over)
    return row


# ----------------------------------------------------------------- _valid
def test_a_normal_bar_is_valid():
    assert CandleStore._valid(bar(0))


@pytest.mark.parametrize("field", ["time", "open", "high", "low", "close"])
@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_non_finite_ohlc_or_time_is_rejected(field, bad):
    assert CandleStore._valid(bar(0, **{field: bad})) is False


@pytest.mark.parametrize("bad", [NAN, INF, -1.0, "x"])
def test_bad_volume_is_rejected(bad):
    assert CandleStore._valid(bar(0, volume=bad)) is False


def test_missing_or_null_volume_is_allowed_and_means_no_volume_feed():
    no_volume = {k: v for k, v in bar(0).items() if k != "volume"}
    assert CandleStore._valid(no_volume)
    assert CandleStore._valid(bar(0, volume=None))


def test_incoherent_bars_are_still_rejected():
    assert not CandleStore._valid(bar(0, high=98.0))            # high below low
    assert not CandleStore._valid(bar(0, close=150.0))          # close outside range
    assert not CandleStore._valid(bar(0, open=0.0))             # non-positive
    assert not CandleStore._valid({"time": 1, "open": 1})       # missing fields


# ------------------------------------------------------------------- seed
def test_seed_keeps_one_bar_per_time_with_the_later_row_winning():
    st = CandleStore()
    rows = [bar(i) for i in range(80)]
    rows.append(bar(40, close=104.8, volume=7.0))              # overlapping backfill page
    st.seed("EURUSD", "M15", rows)
    got = st.get("EURUSD", "M15")
    times = [r["time"] for r in got]
    assert len(got) == 80 and times == sorted(set(times))
    assert got[40]["volume"] == 7.0


def test_seed_sorts_and_drops_invalid_rows():
    st = CandleStore()
    st.seed("EURUSD", "M15", [bar(2), bar(0), bar(1, close=NAN), bar(3, high=INF)])
    assert [r["time"] for r in st.get("EURUSD", "M15")] == [bar(0)["time"], bar(2)["time"]]


def _orchestrator_over(store):
    o = object.__new__(Orchestrator)
    o.cfg = SimpleNamespace(timeframes=["M15"])
    o.fm = SimpleNamespace(store=store)
    return o


def test_snapshot_builds_from_a_series_seeded_with_overlapping_pages():
    st = CandleStore()
    st.seed("EURUSD", "M15", [bar(i) for i in range(80)] + [bar(10), bar(41), bar(79)])
    snap = _orchestrator_over(st)._build_snapshot("EURUSD")
    assert snap is not None
    series = snap.series["M15"]
    assert isinstance(series, Series) and len(series.candles) == 80


# --------------------------------------------------------------- on_price
def _manager():
    async def emit(*_a, **_k):
        return None
    return FeedManager(get_settings(), EventBus(), emit)


@pytest.mark.parametrize("bad", [INF, -INF, NAN, 0.0, -1.0, None])
def test_non_finite_or_non_positive_prices_never_reach_price_or_candles(bad):
    fm = _manager()
    asyncio.run(fm.on_price("EURUSD", bad, "mt5_ea"))
    assert "EURUSD" not in fm.store.last_prices
    assert not fm.store.stores.get("EURUSD")


def test_bad_bid_ask_and_change_are_nulled_not_stored():
    fm = _manager()
    asyncio.run(fm.on_price("EURUSD", 1.1, "mt5_ea", bid=INF, ask=INF, change=INF))
    row = fm.store.last_prices["EURUSD"]
    assert row["price"] == 1.1
    assert row["bid"] is None and row["ask"] is None and row["change"] is None


def test_good_quote_is_stored_unchanged():
    fm = _manager()
    asyncio.run(fm.on_price("EURUSD", 1.1, "mt5_ea", bid=1.0999, ask=1.1001, change=-0.2))
    row = fm.store.last_prices["EURUSD"]
    assert (row["price"], row["bid"], row["ask"], row["change"]) == (1.1, 1.0999, 1.1001, -0.2)
