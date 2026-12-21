"""Intel analytics: exact maths for strength, correlation, volatility, sessions (DST!) and risk regime."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime

import pytest

from intel.analytics import (
    RISK_WEIGHTS,
    correlation_matrix,
    currency_strength,
    fx_weekend,
    move_z,
    pct_change,
    risk_regime,
    sessions,
    volatility_regime,
)
from intel.service import IntelService

H = 3_600_000
T0 = 1_700_000_000_000 // H * H


def rows(closes, spread=0.002, start=T0, step=H):
    return [{"time": start + i * step, "open": c, "high": c * (1 + spread), "low": c * (1 - spread), "close": c}
            for i, c in enumerate(closes)]


def test_pct_change_and_short_history():
    r = rows([100, 101, 102, 110])
    assert pct_change(r, 3) == pytest.approx(10.0)
    assert pct_change(r, 4) is None and pct_change(r, 0) is None


def test_move_z_standardises_by_the_markets_own_volatility():
    rnd = random.Random(1)
    calm = [100 * math.exp(sum(rnd.gauss(0, 0.001) for _ in range(i))) for i in range(1, 200)]
    wild = [100 * math.exp(sum(rnd.gauss(0, 0.02) for _ in range(i))) for i in range(1, 200)]
    # the same +1% final move is huge for the calm market and ordinary for the wild one
    calm[-1], wild[-1] = calm[-2] * 1.01, wild[-2] * 1.01
    _, zc = move_z(rows(calm), 1)
    _, zw = move_z(rows(wild), 1)
    assert zc > 5 * zw and zw is not None
    assert move_z(rows([1, 2, 3]), 1) == (None, None)


def test_currency_strength_is_centred_and_signed_correctly():
    out = currency_strength({"EURUSD": 1.0, "GBPUSD": -1.0, "USDJPY": 0.5})
    s = {r["ccy"]: r["strength"] for r in out["currencies"]}
    # moves vs USD: EUR +1, GBP -1, JPY -0.5 (inverse of USDJPY), USD 0 -> mean -0.125
    assert s["EUR"] == pytest.approx(1.125) and s["GBP"] == pytest.approx(-0.875)
    assert s["JPY"] == pytest.approx(-0.375) and s["USD"] == pytest.approx(0.125)
    assert sum(s.values()) == pytest.approx(0.0, abs=1e-9)
    assert next(r["ccy"] for r in out["currencies"]) == "EUR" and out["currencies"][0]["rank"] == 1
    assert currency_strength({"XAUUSD": 3.0})["currencies"] == []
    assert {r["ccy"] for r in currency_strength({"EURUSD": 0.2})["currencies"]} == {"EUR", "USD"}


def test_correlation_finds_pairs_inverses_clusters_and_ignores_noise():
    rnd = random.Random(7)
    base = [0.0]
    for _ in range(200):
        base.append(base[-1] + rnd.gauss(0, 0.01))
    noise = [0.0]
    for _ in range(200):
        noise.append(noise[-1] + rnd.gauss(0, 0.01))
    px = lambda path, k=1.0: [100 * math.exp(k * x) for x in path]  # noqa: E731
    series = {"A": rows(px(base)), "B": rows(px(base, 2.0)),                       # same moves, different scale
              "C": rows(px(base, -1.0)), "D": rows(px(noise))}                     # inverse; independent
    out = correlation_matrix(series, lookback=150)
    idx = {s: i for i, s in enumerate(out["symbols"])}
    m = out["matrix"]
    assert m[idx["A"]][idx["B"]] == pytest.approx(1.0, abs=1e-3)
    assert m[idx["A"]][idx["C"]] == pytest.approx(-1.0, abs=1e-3)
    assert abs(m[idx["A"]][idx["D"]]) < 0.35 and m[idx["A"]][idx["A"]] == 1.0
    assert m[idx["B"]][idx["A"]] == m[idx["A"]][idx["B"]]                            # symmetric
    assert {frozenset(p) for p in [("A", "B"), ("A", "C")]} <= {frozenset((p["a"], p["b"])) for p in out["notable"]}
    assert ["A", "B", "C"] in out["clusters"] and all("D" not in c for c in out["clusters"])


def test_correlation_aligns_on_timestamps_and_nulls_thin_overlap():
    rnd = random.Random(3)
    path = [100.0]
    for _ in range(150):
        path.append(path[-1] * math.exp(rnd.gauss(0, 0.005)))
    weekdays = rows(path)
    late = rows(path, start=T0 + 10_000 * H)                                         # never overlaps in time
    out = correlation_matrix({"X": weekdays, "Y": late}, lookback=140)
    assert out["matrix"][0][1] is None and out["overlap"][0][1] == 0
    short = correlation_matrix({"X": weekdays, "Z": rows(path[:20])})
    assert short["symbols"] == ["X"]


def test_volatility_regime_labels_expansion_against_its_own_history():
    rnd = random.Random(5)
    px = [100.0]
    for _ in range(300):
        px.append(px[-1] * math.exp(rnd.gauss(0, 0.002)))
    quiet = rows(px, spread=0.001)
    calm = volatility_regime(quiet)
    spike = rows(px, spread=0.001)
    for r in spike[-20:]:
        r["high"], r["low"] = r["close"] * 1.03, r["close"] * 0.97
    hot = volatility_regime(spike)
    assert hot["atrPct"] > 5 * calm["atrPct"] and hot["label"] == "extreme" and hot["percentile"] >= 95
    assert volatility_regime(rows([1.0] * 20)) is None


def test_sessions_follow_local_time_across_daylight_saving():
    wed = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)        # 14:00 GMT, 09:00 New York (EST)
    s = {x["name"]: x for x in sessions(wed)["sessions"]}
    assert s["London"]["open"] and s["New York"]["open"] and not s["Tokyo"]["open"]
    assert s["London"]["minutes"] == 180 and s["London"]["next"] == "closes"            # closes 17:00 GMT
    assert s["New York"]["minutes"] == 480                                              # closes 17:00 EST = 22:00 UTC
    assert sessions(wed)["overlap"] == "London / New York" and sessions(wed)["liquidity"] == "peak"
    # the same wall-clock UTC hour in July: London is on BST (UTC+1) so it closes an hour EARLIER in UTC
    jul = datetime(2026, 7, 15, 14, 0, tzinfo=UTC)
    sj = {x["name"]: x for x in sessions(jul)["sessions"]}
    assert sj["London"]["minutes"] == 120 and sj["New York"]["minutes"] == 420


def test_weekend_everything_closed_with_exact_minutes_to_reopen():
    sat = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    out = sessions(sat)
    assert out["open"] == [] and out["liquidity"] == "thin" and out["fxWeekend"] is True
    syd = next(x for x in out["sessions"] if x["name"] == "Sydney")
    assert syd["next"] == "opens" and syd["minutes"] == 1920                              # Mon 07:00 AEDT = Sun 20:00 UTC
    assert fx_weekend(datetime(2026, 12, 18, 22, 5, tzinfo=UTC)) is True          # Fri 17:05 New York
    assert fx_weekend(datetime(2026, 12, 18, 21, 55, tzinfo=UTC)) is False        # Fri 16:55 New York
    assert fx_weekend(datetime(2026, 12, 20, 22, 5, tzinfo=UTC)) is False         # Sun 17:05 New York
    with pytest.raises(ValueError):
        sessions(datetime(2026, 12, 19, 12, 0))


def test_risk_regime_direction_clipping_and_coverage():
    on = risk_regime({"BTCUSDT": 2, "ETHUSDT": 2, "USDJPY": 1.5, "UUP": -2, "XAUUSD": -1})
    off = risk_regime({"BTCUSDT": -2, "ETHUSDT": -2, "USDJPY": -1.5, "UUP": 2, "XAUUSD": 1})
    assert on["label"] == "RISK-ON" and on["score"] > 25 and off["label"] == "RISK-OFF" and off["score"] < -25
    assert on["score"] == -off["score"]                                                    # symmetric by construction
    assert risk_regime({"BTCUSDT": 1, "UUP": 1})["label"] == "MIXED"                       # risk asset up AND dollar up
    wild = risk_regime({"BTCUSDT": 50, "ETHUSDT": 50})
    assert wild["components"][0]["z"] == 3.0 and -100 <= wild["score"] <= 100              # clipped, cannot dominate
    assert risk_regime({})["label"] == "UNKNOWN"
    full = risk_regime({s: 0.1 for s in RISK_WEIGHTS})
    assert full["coverage"] == 1.0 and risk_regime({"BTCUSDT": 1})["coverage"] < 0.3


class _Store:
    def __init__(self, data):
        self.d, self.last_prices = data, {}

    def get(self, s, tf):
        return self.d.get((s, tf), [])


def test_service_snapshot_end_to_end_and_degrades_gracefully():
    rnd = random.Random(2)

    def walk(n, vol, base):
        p, out = base, []
        for _ in range(n):
            p *= math.exp(rnd.gauss(0, vol))
            out.append(p)
        return out

    data = {}
    for sym, base, vol in (("EURUSD", 1.08, 0.001), ("GBPUSD", 1.27, 0.001), ("USDJPY", 150.0, 0.001),
                           ("BTCUSDT", 97000.0, 0.01), ("UUP", 28.4, 0.0008)):
        data[(sym, "H1")] = rows(walk(300, vol, base))
        data[(sym, "D1")] = rows(walk(120, vol * 4, base), step=24 * H)
    svc = IntelService(type("FM", (), {"store": _Store(data)})(), ["EURUSD", "GBPUSD", "USDJPY", "BTCUSDT", "UUP", "XAUUSD"])
    now = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
    snap = svc.snapshot(now=now)
    assert snap["ok"] and snap["sessions"]["overlap"] == "London / New York"
    assert {r["ccy"] for r in snap["strength"]["h24"]["currencies"]} == {"USD", "EUR", "GBP", "JPY"}
    assert snap["risk"]["label"] in {"RISK-ON", "RISK-OFF", "MIXED"} and 0 < snap["risk"]["coverage"] <= 1
    assert snap["movers"][0]["symbol"] in {"EURUSD", "GBPUSD", "USDJPY", "BTCUSDT", "UUP"}
    assert snap["movers"][0]["chg24h"] is not None and abs(snap["movers"][0]["chg24h"]) >= abs(snap["movers"][-1]["chg24h"])
    assert "XAUUSD" not in snap["volatility"]                       # no data for it: omitted, not invented
    assert len(snap["correlation"]["symbols"]) == 5 and snap["movers"]
    assert all(m["symbol"] != "XAUUSD" for m in snap["movers"])
