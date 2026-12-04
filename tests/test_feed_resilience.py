"""Feed resilience: backoff maths, supervision, and the websocket watchdogs,
exercised against real local websocket servers (no mocks of the transport)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from websockets.asyncio.server import serve

from feeds.base import Backoff, FeedStats, supervise
from feeds.ws_feeds import BinanceFeed, DerivFeed


# ------------------------------------------------------------------ Backoff
def test_backoff_grows_geometrically_and_caps():
    b = Backoff(initial=1.0, factor=2.0, cap=10.0, jitter=0.0)
    assert [b.next() for _ in range(6)] == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0]


def test_backoff_reset_returns_to_initial():
    b = Backoff(initial=1.0, factor=2.0, cap=10.0, jitter=0.0)
    b.next(), b.next(), b.next()
    b.reset()
    assert b.next() == 1.0


@pytest.mark.parametrize("rng,expected", [(0.5, 10.0), (0.0, 8.0), (1.0, 12.0)])
def test_backoff_jitter_stays_within_bounds(rng, expected):
    b = Backoff(initial=10.0, factor=1.0, cap=10.0, jitter=0.2, rng=lambda: rng)
    assert b.next() == pytest.approx(expected)


def test_backoff_jitter_actually_varies_by_default():
    delays = {Backoff(initial=10, factor=1, cap=10).next() for _ in range(20)}
    assert len(delays) > 1 and all(8.0 <= d <= 12.0 for d in delays)


@pytest.mark.parametrize("kw", [{"initial": 0}, {"factor": 0.5}, {"initial": 5, "cap": 1}, {"jitter": 1.0}])
def test_backoff_rejects_nonsense(kw):
    with pytest.raises(ValueError):
        Backoff(**kw)


# ---------------------------------------------------------------- supervise
def test_supervisor_restarts_a_crashing_feed_with_growing_delays():
    calls, sleeps = [], []

    async def run():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")

    async def fake_sleep(d):
        sleeps.append(d)

    stats = FeedStats("x", [])
    asyncio.run(supervise("x", run, stats, Backoff(initial=1, factor=2, cap=60, jitter=0), fake_sleep))
    assert len(calls) == 3 and sleeps == [1.0, 2.0] and stats.errors == 2


def test_supervisor_does_not_restart_a_feed_that_returns_cleanly():
    calls = []

    async def run():
        calls.append(1)

    asyncio.run(supervise("disabled", run))
    assert calls == [1]


def test_supervisor_propagates_cancellation():
    async def run():
        await asyncio.sleep(60)

    async def main():
        t = asyncio.create_task(supervise("x", run))
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    asyncio.run(main())


# ------------------------------------------------------------ local ws server
class Server:
    """A websocket server whose behaviour per connection is a coroutine."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.connections = 0

    async def __aenter__(self):
        async def handler(ws):
            self.connections += 1
            await self.behaviour(ws)
        self._srv = await serve(handler, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self._srv.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc):
        self._srv.close()
        await self._srv.wait_closed()


async def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


def fast_backoff():
    return Backoff(initial=0.05, factor=1.0, cap=0.05, jitter=0.0)


def trade(price, sym="BTCUSDT", t=None):
    return json.dumps({"data": {"e": "trade", "s": sym, "p": str(price),
                                "T": t or int(time.time() * 1000)}})


# ------------------------------------------------------------------ Binance
def test_binance_streams_valid_trades():
    got = []

    async def on_price(*a, **k):
        got.append((a, k))

    async def behaviour(ws):
        await ws.send(trade(60000.5))
        await asyncio.sleep(0.5)

    async def main():
        async with Server(behaviour) as srv:
            feed = BinanceFeed(["BTCUSDT"], on_price, url=srv.url, backoff=fast_backoff())
            task = asyncio.create_task(feed.run())
            assert await wait_for(lambda: got)
            task.cancel()
        return got[0]

    (sym, price, source), kw = asyncio.run(main())
    assert (sym, price, source) == ("BTCUSDT", 60000.5, "binance") and kw["ts_ms"] > 0


def test_binance_reconnects_when_the_stream_goes_silent():
    async def behaviour(ws):
        await ws.wait_closed()          # accepts the connection, never sends a tick

    async def main():
        async with Server(behaviour) as srv:
            feed = BinanceFeed(["BTCUSDT"], lambda *a, **k: None, url=srv.url,
                               no_tick_timeout_s=0.2, backoff=fast_backoff())
            task = asyncio.create_task(feed.run())
            ok = await wait_for(lambda: srv.connections >= 3, timeout=5)
            task.cancel()
            return ok, feed.stats.errors

    ok, errors = asyncio.run(main())
    assert ok and errors >= 2


def test_binance_backoff_resets_only_on_a_real_tick_not_on_a_bare_connect():
    class Counting(Backoff):
        resets = 0

        def reset(self):
            type(self).resets += 1
            super().reset()

    async def silent(ws):
        await ws.wait_closed()

    async def ticking(ws):
        await ws.send(trade(1.0))
        await asyncio.sleep(0.3)

    async def run_with(behaviour):
        Counting.resets = 0
        async with Server(behaviour) as srv:
            async def sink(*a, **k):
                return None
            feed = BinanceFeed(["BTCUSDT"], sink, url=srv.url, no_tick_timeout_s=0.15,
                               backoff=Counting(initial=0.05, factor=1.0, cap=0.05, jitter=0.0))
            task = asyncio.create_task(feed.run())
            await wait_for(lambda: srv.connections >= 2, timeout=5)
            task.cancel()
        return Counting.resets

    assert asyncio.run(run_with(silent)) == 0
    assert asyncio.run(run_with(ticking)) >= 1


def test_binance_with_no_tradable_symbols_does_not_connect_at_all():
    async def behaviour(ws):
        await ws.wait_closed()

    async def main():
        async with Server(behaviour) as srv:
            feed = BinanceFeed(["EURUSD", "XAUUSD"], lambda *a, **k: None, url=srv.url)
            assert feed.enabled is False
            await asyncio.wait_for(feed.run(), timeout=1)     # returns immediately
            return srv.connections

    assert asyncio.run(main()) == 0


@pytest.mark.parametrize("frame", [
    "not json", "[]", "null", '"str"', json.dumps({"data": {"e": "kline"}}),
    json.dumps({"data": {"e": "trade", "s": "BTCUSDT", "p": "0"}}),
    json.dumps({"data": {"e": "trade", "s": "BTCUSDT", "p": "-5"}}),
    json.dumps({"data": {"e": "trade", "s": "BTCUSDT", "p": "NaN"}}),
    json.dumps({"data": {"e": "trade", "s": "BTCUSDT", "p": "abc"}}),
    json.dumps({"data": {"e": "trade", "s": "DOGEUSDT", "p": "1"}}),
    json.dumps({"data": {"e": "trade", "s": "BTCUSDT"}}),
])
def test_binance_ignores_malformed_or_invalid_frames(frame):
    got = []

    async def on_price(*a, **k):
        got.append(a)

    feed = BinanceFeed(["BTCUSDT"], on_price)
    assert asyncio.run(feed._handle(frame)) is False and got == []


# -------------------------------------------------------------------- Deriv
def deriv_tick(sym="frxEURUSD", quote=1.1):
    return json.dumps({"msg_type": "tick", "tick": {"symbol": sym, "quote": quote,
                                                   "epoch": int(time.time())}})


def test_deriv_watchdog_window_is_fresh_for_each_connection():
    """Regression: the previous connection's last-tick time used to carry over, so the
    first idle second on a *new* connection looked like a 25 s outage and forced a reconnect."""
    got = []

    async def on_price(*a, **k):
        got.append(a)

    async def behaviour(ws):
        await asyncio.sleep(1.25)       # longer than recv's 1 s poll, shorter than the watchdog
        await ws.send(deriv_tick())
        await asyncio.sleep(0.5)

    async def main():
        async with Server(behaviour) as srv:
            feed = DerivFeed("1", ["EURUSD"], on_price, None, urls=[srv.url],
                             no_tick_timeout_s=2.5, backoff=fast_backoff())
            feed._last_tick_ms = 1.0     # as if the previous connection died long ago
            task = asyncio.create_task(feed.run())
            ok = await wait_for(lambda: got, timeout=5)
            conns = srv.connections
            task.cancel()
            return ok, conns

    ok, conns = asyncio.run(main())
    assert ok and conns == 1 and got[0][:2] == ("EURUSD", 1.1)


def test_deriv_watchdog_still_reconnects_a_genuinely_silent_connection():
    async def behaviour(ws):
        await ws.wait_closed()

    async def main():
        async with Server(behaviour) as srv:
            feed = DerivFeed("1", ["EURUSD"], lambda *a, **k: None, None, urls=[srv.url],
                             no_tick_timeout_s=1.2, backoff=fast_backoff())
            task = asyncio.create_task(feed.run())
            ok = await wait_for(lambda: srv.connections >= 2, timeout=8)
            task.cancel()
            return ok

    assert asyncio.run(main())


def test_deriv_handle_reports_whether_a_tick_was_valid():
    got = []

    async def on_price(*a, **k):
        got.append(a)

    feed = DerivFeed("1", ["EURUSD"], on_price, None)
    good = json.loads(deriv_tick())
    assert asyncio.run(feed._handle(good)) is True
    for bad in ({"msg_type": "tick", "tick": {"symbol": "frxEURUSD", "quote": 0}},
                {"msg_type": "tick", "tick": {"symbol": "other", "quote": 1.0}},
                {"msg_type": "tick", "tick": {"symbol": "frxEURUSD", "quote": "x"}},
                {"msg_type": "pong"}):
        assert asyncio.run(feed._handle(bad)) is False
    assert len(got) == 1
