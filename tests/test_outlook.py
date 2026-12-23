from scanner.outlook import DAY, HOUR, guard, muted_setups, symbol_outlook


def calls(n, r):
    return [{"setup": "range_breakout", "timeframe": "H1", "r": r + (i % 2) * 0.1} for i in range(n)]


def test_only_a_proven_loser_is_muted():
    assert muted_setups(calls(19, -1)) == set()
    assert muted_setups(calls(25, 1.0)) == set()
    assert muted_setups(calls(25, -1)) == {("range_breakout", "H1")}


def test_guard_flags_conflict_and_news():
    o = {"symbol": "EURUSD", "setup": "x", "timeframe": "H1", "direction": "BUY", "quality": 80, "grade": "A"}
    guard(o, set(), {"status": "SIGNAL", "lean": "SELL"}, [{"impact": "high", "currency": "EUR", "time": 60_000, "name": "ECB"}], 0)
    assert (o["signal"], o["grade"], o["quality"], len(o["warnings"])) == ("conflicts", "C", 59, 2)


def test_outlook_for_a_steady_rise():
    days = [{"time": i * DAY, "open": 100 + i, "close": 101 + i, "high": 102 + i, "low": 99 + i} for i in range(120)]
    hours = [{**days[0], "time": d * DAY + h * HOUR} for d in range(100, 120) for h in range(21)]
    out = symbol_outlook("XAUUSD", days, hours, {}, None, [], 120 * DAY + HOUR)
    assert out["bias"] == "UP" and out["record"]["proven"] and out["sessions"][0]["days"] == 20
    assert symbol_outlook("XAUUSD", days[:10], [], {}, None, [], 120 * DAY) is None
