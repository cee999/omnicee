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


def _days(n):
    return [{"time": i * DAY, "open": 100 + i, "close": 101 + i, "high": 102 + i, "low": 99 + i} for i in range(n)]


def test_triggers_always_sit_either_side_of_the_price():
    for price in (90.0, 219.0, 220.5, 300.0):
        p = symbol_outlook("BTCUSDT", _days(120), [], {}, None, [], 120 * DAY, price)["plan"]
        assert p["upTrigger"] is None or p["upTrigger"] > price
        assert p["downTrigger"] is None or p["downTrigger"] < price
        if p["upTarget"] and p["downTarget"]:
            assert p["downTarget"] < p["downTrigger"] < p["upTrigger"] < p["upTarget"]


def test_gold_is_reported_closed_at_the_weekend_but_crypto_is_not():
    saturday = 121 * DAY + 12 * HOUR          # 1970-05-02
    gold = symbol_outlook("XAUUSD", _days(121), [], {}, None, [], saturday, 220.0)
    assert gold["market"] == "closed" and gold["rangeUsed"] is None and gold["news"] == []
    assert symbol_outlook("BTCUSDT", _days(121), [], {}, None, [], saturday)["market"] == "open"


def test_no_reliable_price_means_no_plan():
    assert symbol_outlook("BTCUSDT", _days(120), [], {}, None, [], 120 * DAY)["plan"] is None


def test_a_target_is_never_on_top_of_its_trigger():
    from scanner.outlook import plan

    p = plan({"a": 101.0, "b": 101.2, "c": 104.0, "d": 99.0, "e": 98.9}, 100.0, 10.0)
    assert (p["upTrigger"], p["upTarget"], p["downTrigger"], p["downTarget"]) == (101.0, 104.0, 99.0, None)
