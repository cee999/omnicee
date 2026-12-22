import numpy as np

from analytics.market_map import H1_MS, build_market_map, correlation

T0 = 1_800_000_000_000 // H1_MS * H1_MS


def _rows(closes, spread=0.2):
    return [{"time": T0 + i * H1_MS, "open": c, "high": c + spread, "low": c - spread, "close": c, "volume": 1} for i, c in enumerate(closes)]


def _walk(n, seed, drift=0.0, vol=0.002, start=100.0):
    r = np.random.default_rng(seed)
    return list(start * np.exp(np.cumsum(r.normal(drift, vol, n))))


def test_identical_markets_are_perfectly_correlated_and_flagged():
    a = _walk(300, 1)
    out = build_market_map({"XAUUSD": _rows(a), "BTCUSDT": _rows([x * 3 for x in a])}, ["XAUUSD", "BTCUSDT"])
    assert out["matrix"][0][1] == 1.0
    assert out["highlyRelated"] and "mostly one bet" in out["highlyRelated"][0]["meaning"]


def test_opposite_markets_are_negatively_correlated_with_the_right_words():
    a = _walk(300, 2)
    inv = [20000 / x for x in a]
    out = build_market_map({"EURUSD": _rows(a), "UUP": _rows(inv)}, ["EURUSD", "UUP"])
    assert out["matrix"][0][1] < -0.95
    assert "opposite directions" in out["highlyRelated"][0]["meaning"]


def test_independent_markets_are_not_flagged():
    out = build_market_map({"XAUUSD": _rows(_walk(300, 3)), "USOIL": _rows(_walk(300, 4))}, ["XAUUSD", "USOIL"])
    assert abs(out["matrix"][0][1]) < 0.4 and out["highlyRelated"] == []


def test_markets_with_too_little_history_are_reported_missing_not_guessed():
    out = build_market_map({"XAUUSD": _rows(_walk(300, 5)), "BTCUSDT": _rows(_walk(20, 6))}, ["XAUUSD", "BTCUSDT"])
    assert out["missing"] == ["BTCUSDT"] and out["symbols"] == ["XAUUSD"]
    assert correlation({}, {})[0] is None


def test_dollar_strength_combines_pairs_with_the_right_sign():
    up_dollar = {"EURUSD": _rows(_walk(300, 7, drift=-0.001)), "GBPUSD": _rows(_walk(300, 8, drift=-0.001)),
                 "USDJPY": _rows(_walk(300, 9, drift=0.001)), "UUP": _rows(_walk(300, 10, drift=0.001))}
    out = build_market_map(up_dollar, list(up_dollar))
    assert out["dollar"]["day"] > 0 and "firmer" in out["dollar"]["words"]


def test_movers_are_ranked_and_describe_stretch_in_words():
    rising = [100 + i * 0.05 for i in range(300)]
    flat = [100 + (i % 2) * 0.1 for i in range(300)]
    out = build_market_map({"XAUUSD": _rows(rising), "USOIL": _rows(flat)}, ["XAUUSD", "USOIL"])
    assert out["movers"][0]["symbol"] == "XAUUSD"
    assert out["movers"][0]["stretchWords"]
