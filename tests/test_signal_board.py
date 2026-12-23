"""Live-board expiry for scanner setups, and the signal history fallback."""

import asyncio
from collections import deque
from types import SimpleNamespace

from api import server
from scanner.service import LIVE_TTL_MS, ChartScanner

H1 = 3_600_000
NOW = 1_000 * H1


def _scanner() -> ChartScanner:
    return ChartScanner(None, ["XAUUSD"], ["H1"], emit=None)


def _opp(oid: str, opened: int, confirmed: bool = True) -> dict:
    return {"id": oid, "timeframe": "H1", "triggeredAt": opened, "confirmed": confirmed}


def test_setup_is_dated_from_candle_close_and_expires():
    fresh, old = _opp("new", NOW - H1 - H1 // 2), _opp("old", NOW - LIVE_TTL_MS["H1"] - H1)
    live = _scanner()._stamp([fresh, old], NOW)
    assert [o["id"] for o in live] == ["new"]
    assert fresh["signaledAt"] == NOW - H1 // 2
    assert fresh["expiresAt"] == fresh["signaledAt"] + LIVE_TTL_MS["H1"]


def test_forming_setup_keeps_its_first_sighting():
    sc = _scanner()
    sc._stamp([_opp("f", NOW, confirmed=False)], NOW)
    later = _opp("f", NOW, confirmed=False)
    sc._stamp([later], NOW + 60_000)
    assert later["signaledAt"] == NOW
    sc._stamp([], NOW + 120_000)
    assert sc._first_seen == {}


def test_signal_history_falls_back_to_memory_without_a_database(monkeypatch):
    kept = deque([{"id": "a", "symbol": "XAUUSD"}, {"id": "b", "symbol": "EURUSD"}])
    monkeypatch.setattr(server, "_db", lambda _r: None)
    monkeypatch.setattr(server, "_engine", lambda _r: SimpleNamespace(recent_signals=kept))
    out = asyncio.run(server.signals(None, symbol="eurusd", limit=10))
    assert out["source"] == "memory" and [s["id"] for s in out["signals"]] == ["b"]
