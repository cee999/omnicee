"""One symbol, one instrument: the price faults that put wrong levels on the scanner."""

import time

from feeds.history import HistoryBackfill
from feeds.rest_pollers import YahooQuotePoller
from scanner.service import ChartScanner


def test_spot_gold_is_never_filled_from_the_future():
    assert "XAUUSD" not in HistoryBackfill.YAHOO and "XAUUSD" not in YahooQuotePoller.MAP


def test_gold_history_uses_spot_provider_only_with_a_key():
    assert HistoryBackfill(None, ["XAUUSD"], ["H1"]).symbols == []
    keyed = HistoryBackfill(None, ["XAUUSD"], ["H1"], twelve_key="k")
    assert [name for name, _ in keyed._providers("XAUUSD", "H1", thin=False)] == ["twelvedata"]


def test_no_levels_without_a_current_live_price(monkeypatch):
    monkeypatch.setattr("scanner.service.is_open", lambda *_: True)   # not dependent on the weekday
    now = int(time.time() * 1000)
    sc = ChartScanner(None, ["XAUUSD"], ["H1"], emit=None)
    for row, ok in [({"source": "tradingview", "atMs": now}, True),
                    ({"source": "history", "atMs": now}, False),
                    ({"source": "frankfurter", "atMs": now}, False),
                    ({"source": "tradingview", "atMs": now - 3_600_000}, False)]:
        sc.fm = type("F", (), {"store": type("S", (), {"last_prices": {"XAUUSD": row}})()})()
        assert sc._quotable("XAUUSD", now) is ok
