import asyncio
import contextlib
import logging

import feeds.ws_feeds as ws
from feeds.base import FeedStats, looks_blocked


def test_blocked_hosts_are_recognised_but_ordinary_errors_are_not():
    assert looks_blocked(Exception("server rejected WebSocket connection: HTTP 451"))
    assert looks_blocked("HTTP 530")
    assert not looks_blocked(Exception("connection reset by peer"))


def test_blocked_feed_logs_once_and_backs_off_for_minutes_not_seconds(caplog):
    st = FeedStats("binance")
    with caplog.at_level(logging.WARNING):
        delays = [st.mark_blocked("HTTP 451") for _ in range(5)]
    assert delays == [900.0, 1800.0, 3600.0, 3600.0, 3600.0]
    assert sum("feed blocked" in r.message for r in caplog.records) == 1
    assert st.as_dict()["blocked"] is True


def test_a_real_tick_clears_the_blocked_state():
    st = FeedStats("deriv")
    st.mark_blocked("HTTP 530")
    st.mark_ok()
    assert st.blocked is False and st.mark_blocked("HTTP 530") == 900.0


def test_binance_feed_waits_a_long_time_after_a_block(monkeypatch):
    sleeps: list[float] = []
    real = asyncio.sleep

    async def fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError
        await real(0)

    class Refuse:
        async def __aenter__(self):
            raise Exception("server rejected WebSocket connection: HTTP 451")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(ws.websockets, "connect", lambda *a, **k: Refuse())
    monkeypatch.setattr(ws.asyncio, "sleep", fake_sleep)
    feed = ws.BinanceFeed(["BTCUSDT"], on_price=None)
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(feed.run())
    assert sleeps[0] == 900.0 and sleeps[1] == 1800.0
