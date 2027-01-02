"""The live track record must only score calls a user could have taken, on candles that really exist."""

from __future__ import annotations

from scanner.service import ChartScanner

H = 3_600_000
T0 = 1_700_000_000_000 // H * H


class _Store:
    def __init__(self, series):
        self.series, self.last_prices = series, {}

    def get(self, s, tf):
        return self.series.get((s, tf), [])


def _scanner(bars):
    async def emit(*_):
        pass
    fm = type("FM", (), {"store": _Store({("EURUSD", "H1"): bars})})()
    return ChartScanner(fm, ["EURUSD"], ["H1"], emit, interval_s=2)


def _bar(k, lo=99.5, hi=101.0, close=100.0):
    return {"time": T0 + k * H, "open": 100.0, "high": hi, "low": lo, "close": close, "volume": 1.0}


def _opp(**kw):
    return {"id": "a", "symbol": "EURUSD", "timeframe": "H1", "setup": "range_breakout", "setupLabel": "Range breakout",
            "direction": "BUY", "grade": "A", "quality": 80, "entry": 100.0, "stop": 98.0, "target1": 103.0,
            "triggeredAt": T0, "confirmed": True, "ageBars": 1, "price": 100.0} | kw


def test_a_setup_first_seen_hours_late_is_not_scored():
    sc = _scanner([_bar(k) for k in range(8)])
    sc._track([_opp(ageBars=7)], T0 + 8 * H)           # only the survivors of old signals are still "live"
    assert not sc._open


def test_a_setup_whose_entry_already_ran_away_is_not_scored():
    sc = _scanner([_bar(0), _bar(1)])
    sc._track([_opp(price=101.5)], T0 + 2 * H)         # 0.75R gone: the board hides it, so must the record
    assert not sc._open


def test_a_gap_in_the_candles_never_produces_a_result():
    # process slept: only a live bar far after the signal exists, the signal bar and the path are missing
    sc = _scanner([_bar(10, lo=102.0, hi=104.0, close=103.5)])
    sc._open["a"] = _opp()
    assert sc._track([], T0 + 11 * H) == [] and "a" in sc._open


def test_a_call_too_old_to_verify_is_dropped_not_guessed():
    sc = _scanner([_bar(k) for k in range(500, 700)])  # history has rolled past the signal
    sc._open["a"] = _opp()
    assert sc._track([], T0 + 700 * H) == [] and "a" not in sc._open and not sc.closed


def test_timeout_waits_for_the_last_candle_to_close():
    bars = [_bar(k) for k in range(25)]                # bar 24 has only just opened
    sc = _scanner(bars)
    sc._open["a"] = _opp()
    assert sc._track([], T0 + 24 * H + 60_000) == []
    done = sc._track([], T0 + 25 * H)
    assert [d["outcome"] for d in done] == ["timeout"] and done[0]["bars"] == 24
