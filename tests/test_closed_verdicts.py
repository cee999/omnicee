from api.server import _as_closed


def test_a_closed_market_shows_no_lean_but_keeps_an_open_signal():
    waiting = {"status": "WAIT", "lean": "BUY", "score": 60, "missing": ["x"]}
    out = _as_closed("XAUUSD", waiting)
    assert (out["status"], out["lean"], out["score"]) == ("CLOSED", "NEUTRAL", None)
    assert waiting["lean"] == "BUY"                       # the engine's own copy is untouched
    live = {"status": "LIVE", "lean": "SELL"}
    assert _as_closed("XAUUSD", live) is live
