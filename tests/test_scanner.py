"""Chart scanner: no-lookahead property, detector behaviour, honest statistics."""

from __future__ import annotations

import asyncio
import math
import random

import numpy as np

from scanner.core import (
    RR_T1,
    STOP_ATR,
    Ctx,
    chart_read,
    detect_live,
    signal_masks,
    simulate,
    study_series,
    summarize,
    trend_state,
    wilson,
)
from scanner.service import ChartScanner

H = 3_600_000
T0 = 1_700_000_000_000 // H * H


def walk(n=500, seed=3, drift=0.0, vol=0.004, base=100.0):
    rnd = random.Random(seed)
    p, rows = base, []
    for i in range(n):
        o = p
        c = o * (1 + drift + rnd.gauss(0, vol))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2)))
        lo = min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append({"time": T0 + i * H, "open": o, "high": h, "low": lo, "close": c, "volume": 100.0})
        p = c
    return rows


def test_signals_never_use_future_bars():
    """The property that makes the historical study honest: truncating the future must not move any signal."""
    rows = walk(420, seed=11, drift=0.0008)
    full = signal_masks(Ctx(rows))
    for cut in (200, 260, 333, 419):
        part = signal_masks(Ctx(rows[:cut + 1]))
        for setup in full:
            for side in (0, 1):
                assert full[setup][side][:cut + 1][-1] == part[setup][side][-1], (setup, side, cut)
                assert (full[setup][side][:cut + 1] == part[setup][side]).all(), (setup, side, cut)


def test_trend_pullback_fires_after_a_real_pullback_to_the_ema_zone():
    rows, p = [], 100.0
    steps = [0.003] * 250 + [-0.0045] * 7 + [0.009] + [0.002] * 5   # trend, pullback to EMA zone, rejection candle
    for i, step in enumerate(steps):
        o, c = p, p * (1 + step)
        rows.append({"time": T0 + i * H, "open": o, "high": max(o, c) * 1.0012, "low": min(o, c) * 0.9988,
                     "close": c, "volume": 1.0})
        p = c
    ctx = Ctx(rows)
    longs = np.flatnonzero(signal_masks(ctx)["trend_pullback"][0])
    assert 257 in longs, f"pullback bounce candle at bar 257 not flagged: {longs.tolist()[-5:]}"
    assert not signal_masks(ctx)["trend_pullback"][1][240:].any()     # no shorts against an uptrend


def test_range_breakout_needs_a_first_close_beyond_prior_high():
    rows = walk(200, seed=5, vol=0.0015)
    last = rows[-1]["close"]
    rows.append({"time": rows[-1]["time"] + H, "open": last, "high": last * 1.05, "low": last * 0.999,
                 "close": last * 1.045, "volume": 1.0})
    ctx = Ctx(rows)
    assert signal_masks(ctx)["range_breakout"][0][-1]
    live = detect_live(ctx, H, rows[-1]["time"] + 2 * H)
    ev = next(e for e in live if e.setup == "range_breakout")
    assert ev.direction == 1 and ev.stop < ev.entry < ev.t1 < ev.t2 and ev.confirmed and ev.age == 0
    assert abs((ev.entry - ev.stop) - STOP_ATR * ev.atr) < 1e-9


def test_stopped_out_setup_is_not_reported_live():
    rows = walk(200, seed=5, vol=0.0015)
    last = rows[-1]["close"]
    rows.append({"time": rows[-1]["time"] + H, "open": last, "high": last * 1.05, "low": last * 0.999,
                 "close": last * 1.045, "volume": 1.0})
    ev = next(e for e in detect_live(Ctx(rows), H, rows[-1]["time"] + 2 * H) if e.setup == "range_breakout")
    crash = rows[-1]["close"]
    rows.append({"time": rows[-1]["time"] + H, "open": crash, "high": crash, "low": ev.stop * 0.99,
                 "close": ev.stop * 0.995, "volume": 1.0})
    assert not [e for e in detect_live(Ctx(rows), H, rows[-1]["time"] + 2 * H) if e.setup == "range_breakout"]


def test_simulate_conventions():
    rows = walk(200, seed=1)
    ctx = Ctx(rows)
    assert simulate(ctx, ctx.n - 3, 1) is None            # future incomplete -> not counted
    results = [r for i in range(40, 150) if (r := simulate(ctx, i, 1)) is not None]
    assert results and all(-1.0 <= r <= RR_T1 for r in results)
    # a bar that spans both stop and target counts as a LOSS
    rows2 = walk(60, seed=2)
    c = rows2[40]["close"]
    ctx2 = Ctx(rows2)
    sd = STOP_ATR * ctx2.atr[40]
    rows2[41].update(high=c + RR_T1 * sd * 1.2, low=c - sd * 1.2, open=c, close=c)
    assert simulate(Ctx(rows2), 40, 1, horizon=10) == -1.0


def test_wilson_and_verdicts_are_conservative():
    lo, hi = wilson(6, 10)
    assert 0.25 < lo < 0.6 < hi < 0.88
    assert summarize([RR_T1] * 5 + [-1.0] * 3, [-1.0, RR_T1] * 50)["verdict"] == "insufficient"   # n < 15
    strong = summarize([RR_T1] * 40 + [-1.0] * 10, [RR_T1] * 40 + [-1.0] * 60)   # 80% vs 40% baseline
    assert strong["verdict"] == "supportive" and strong["edgeR"] > 0
    noise = summarize([RR_T1] * 20 + [-1.0] * 30, [RR_T1] * 40 + [-1.0] * 60)    # 40% vs 40%
    assert noise["verdict"] == "unsupported"


def test_chart_read_has_levels_forecast_and_candle_language():
    rows = walk(450, seed=9)
    closed = rows[:-1]
    study = study_series(Ctx(closed))
    read = chart_read(Ctx(rows), study, rows[-1]["close"])
    assert read["trend"] in {"UP", "DOWN", "RANGE"} and read["atr"] > 0
    assert read["forecast"] and read["forecast"]["p10"] < read["forecast"]["p50"] < read["forecast"]["p90"]
    assert 0 <= read["forecast"]["probUp"] <= 1
    assert isinstance(read["lastCandle"], str) and read["levelReaction"]["n"] >= 0
    for lv in read["supports"]:
        assert lv["price"] < read["price"]
    for lv in read["resistances"]:
        assert lv["price"] >= read["price"]


def test_trend_state_classifies_a_drifting_series():
    up = trend_state(Ctx(walk(400, seed=4, drift=0.002, vol=0.002)))
    dn = trend_state(Ctx(walk(400, seed=4, drift=-0.002, vol=0.002)))
    assert (up[-100:] == 1).mean() > 0.7 and (dn[-100:] == -1).mean() > 0.7


# ------------------------------------------------------------- service level
class _Store:
    def __init__(self, series):
        self.series, self.last_prices = series, {}

    def get(self, s, tf):
        return self.series.get((s, tf), [])


class _FM:
    def __init__(self, series):
        self.store = _Store(series)


def test_service_publishes_ranked_opportunities_with_evidence():
    series = {("XAUUSD", "H1"): walk(500, seed=21, drift=0.001), ("XAUUSD", "H4"): walk(500, seed=22, drift=0.001)}
    # make the newest H1 bar a decisive breakout so something is live
    rows = series[("XAUUSD", "H1")]
    for r in rows:
        r["time"] = r["time"] - 800 * H + 0     # keep timestamps in the past, newest bar still "closed"
    last = rows[-1]["close"]
    rows.append({"time": rows[-1]["time"] + H, "open": last, "high": last * 1.06, "low": last * 0.999,
                 "close": last * 1.055, "volume": 1.0})
    emitted = []

    async def emit(ch, payload):
        emitted.append((ch, payload))

    sc = ChartScanner(_FM(series), ["XAUUSD"], ["H1", "H4"], emit, interval_s=2)
    asyncio.run(sc.scan_once())
    snap = sc.snapshot()
    assert snap["seriesScanned"] == 2 and snap["opportunities"], "expected a live breakout opportunity"
    top = snap["opportunities"][0]
    for key in ("entry", "stop", "target1", "riskReward", "reasons", "evidence", "quality", "grade", "scoreBreakdown"):
        assert key in top
    assert top["evidence"]["symbol"]["n"] >= 0 and top["evidence"]["tradeDefinition"]
    assert [o["quality"] for o in snap["opportunities"]] == sorted((o["quality"] for o in snap["opportunities"]), reverse=True)
    assert emitted and emitted[0][0] == "scanner_update"
    assert sc.detail("XAUUSD", "H1")["read"]["levelReaction"] is not None
    assert sc.detail("XAUUSD", "M5") is None


# ------------------------------------------------- advanced detectors (constructed)
def _mk(closes, spread=0.15):
    """Candles whose open is the previous close; deterministic jitter avoids the exact ties
    that real markets almost never have (the swing finder needs strict extremes)."""
    rows, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        rows.append({"time": T0 + i * H, "open": o, "high": max(o, c) + spread + 0.01 * ((i * 37) % 11),
                     "low": min(o, c) - spread - 0.01 * ((i * 53) % 13), "close": c, "volume": 1.0})
        prev = c
    return rows


def _sine(n, amp=2.0, per=12, base=100.0):
    return [base + amp * math.sin(2 * math.pi * i / per) for i in range(n)]


def test_liquidity_sweep_long_fires_on_stop_run_and_not_short():
    rows = _mk(_sine(120))
    trough = min(r["low"] for r in rows[-40:])
    rows.append({"time": rows[-1]["time"] + H, "open": 100.0, "high": 100.6, "low": trough - 0.6,
                 "close": 100.5, "volume": 1.0})
    m = signal_masks(Ctx(rows))["liquidity_sweep"]
    assert m[0][-1] and not m[1][-1]


def test_break_retest_long_needs_the_break_the_hold_and_the_retest():
    rows = _mk([*_sine(100), 102.6, 103.0, 103.2, 103.1])
    rows.append({"time": rows[-1]["time"] + H, "open": 102.3, "high": 103.0, "low": 102.1,
                 "close": 102.9, "volume": 1.0})
    m = signal_masks(Ctx(rows))["break_retest"]
    assert m[0][-1] and not m[1].any()
    # without the breakout the same retest candle is just noise
    flat = _mk(_sine(104))
    flat.append(dict(rows[-1], time=flat[-1]["time"] + H))
    assert not signal_masks(Ctx(flat))["break_retest"][0][-1]


def test_rsi_divergence_fires_when_the_second_low_is_confirmed():
    c = [100.0] * 40
    for _ in range(6):
        c.append(c[-1] * 0.991)           # sharp selloff: RSI collapses
    for _ in range(8):
        c.append(c[-1] * 1.004)
    for _ in range(18):
        c.append(c[-1] * 0.998)           # slow grind to a LOWER low with healthier RSI
    for _ in range(3):
        c.append(c[-1] * 1.006)
    ctx = Ctx(_mk(c, spread=0.05))
    longs = np.flatnonzero(signal_masks(ctx)["rsi_divergence"][0])
    assert longs.size == 1 and not signal_masks(ctx)["rsi_divergence"][1].any()
    sw = [s for s in ctx.swings if not s.is_high and s.index + 2 == longs[0]]
    assert sw, "must fire exactly on the bar the swing low is confirmed (no hindsight)"


def test_every_setup_has_a_label_and_explanation():
    from scanner.core import SETUP_LABELS, _explain
    rows = walk(200, seed=1)
    ctx = Ctx(rows)
    masks = signal_masks(ctx)
    assert set(masks) == set(SETUP_LABELS)
    for setup in SETUP_LABELS:
        for d in (1, -1):
            lines = _explain(ctx, setup, 100, d)
            assert len(lines) == 2 and all(isinstance(x, str) and len(x) > 20 for x in lines)


# ------------------------------------------------------ confluence + track record
def _scanner(series=None, db=None):
    emitted = []

    async def emit(ch, payload):
        emitted.append((ch, payload))

    sc = ChartScanner(_FM(series or {}), ["XAUUSD"], ["H1", "H4", "D1"], emit, interval_s=2, db=db)
    return sc, emitted


def _read(trend, prob):
    return {"trend": trend, "forecast": {"probUp": prob}, "supports": [], "resistances": []}


def test_confluence_is_signed_bounded_and_explainable():
    sc, _ = _scanner()
    sc.reads = {"XAUUSD": {"H1": _read("UP", 0.62), "H4": _read("UP", 0.6), "D1": _read("UP", 0.58)}}
    buy = {"symbol": "XAUUSD", "direction": "BUY", "quality": 85, "timeframe": "H4", "confirmed": True}
    bull = sc._confluence("XAUUSD", [buy])
    assert bull["label"] in {"BUY", "STRONG BUY"} and 0 < bull["score"] <= 100
    assert sum(c["weightPct"] for c in bull["components"]) == 100 and "3 of 3" in bull["agreement"]
    sc.reads = {"XAUUSD": {"H1": _read("DOWN", 0.4), "H4": _read("DOWN", 0.38), "D1": _read("DOWN", 0.4)}}
    bear = sc._confluence("XAUUSD", [dict(buy, direction="SELL")])
    assert bear["label"] in {"SELL", "STRONG SELL"} and -100 <= bear["score"] < 0
    sc.reads = {"XAUUSD": {"H1": _read("UP", 0.55), "H4": _read("DOWN", 0.45), "D1": _read("RANGE", 0.5)}}
    assert sc._confluence("XAUUSD", [])["label"] == "NEUTRAL"       # conflicting timeframes cancel out


def _call(cid="XAUUSD:H1:range_breakout:BUY:1", **kw):
    base = {"id": cid, "symbol": "XAUUSD", "timeframe": "H1", "setup": "range_breakout", "setupLabel": "Range breakout",
            "direction": "BUY", "grade": "A", "quality": 80, "entry": 100.0, "stop": 98.0, "target1": 103.0,
            "triggeredAt": T0, "firstSeen": T0 + 5}
    return base | kw


def _bar(k, lo, hi, close=None):
    return {"time": T0 + k * H, "open": 100.0, "high": hi, "low": lo, "close": close if close is not None else 100.0, "volume": 1.0}


def test_track_record_resolves_win_loss_and_timeout_correctly():
    series = {("XAUUSD", "H1"): [_bar(0, 99, 101)] + [_bar(k, 99.5, 101) for k in range(1, 3)] + [_bar(3, 99.5, 103.4)]}
    sc, _ = _scanner(series)
    sc._open[_call()["id"]] = _call()
    done = sc._track([], 0)
    assert [d["outcome"] for d in done] == ["win"] and done[0]["r"] == RR_T1 and done[0]["bars"] == 3

    # stop and target inside the SAME bar: the stop is assumed first (conservative, same as the study)
    sc2, _ = _scanner({("XAUUSD", "H1"): [_bar(0, 99, 101), _bar(1, 97.5, 103.5)]})
    sc2._open["a"] = _call("a")
    assert sc2._track([], 0)[0]["outcome"] == "loss"

    # nothing hit for 24 bars -> timeout marked to market and clipped to [-1R, +1.5R]
    flat = [_bar(0, 99, 101)] + [_bar(k, 99.5, 101, close=101.0) for k in range(1, 26)]
    sc3, _ = _scanner({("XAUUSD", "H1"): flat})
    sc3._open["b"] = _call("b")
    t = sc3._track([], 0)[0]
    assert t["outcome"] == "timeout" and t["bars"] == 24 and abs(t["r"] - 0.5) < 1e-9


def test_track_record_never_double_counts_and_reports_honest_stats():
    sc, _ = _scanner({("XAUUSD", "H1"): [_bar(0, 99, 101), _bar(1, 99.5, 103.4)]})
    opp = {**_call(), "confirmed": True}
    assert len(sc._track([opp], 0)) == 1
    assert sc._track([opp], 1) == []                    # same id, already closed: not re-opened
    unconfirmed = {**_call("other"), "confirmed": False}
    sc._track([unconfirmed], 2)
    assert "other" not in sc._open                       # forming bars are not scored
    rec = sc.record()
    assert rec["n"] == 1 and rec["wins"] == 1 and rec["hitRate"] == 1.0
    assert rec["ci95"][0] < 0.5                          # one win does not prove anything
    assert rec["byGrade"]["A"]["n"] == 1 and rec["byGrade"]["B"]["n"] == 0


class _MemDB:
    def __init__(self):
        self.rows = []

    def save_scan_outcome(self, doc):
        self.rows.append(doc)
        return True

    def get_scan_outcomes(self, limit=500):
        return list(self.rows)


def test_track_record_survives_a_restart_via_the_database():
    db = _MemDB()
    sc, _ = _scanner({("XAUUSD", "H1"): [_bar(0, 99, 101), _bar(1, 99.5, 103.4)]}, db=db)
    sc._open["x"] = _call("x")
    asyncio.run(sc._persist(sc._track([], 10)))
    assert db.rows and db.rows[0]["outcome"] == "win"
    reborn, _ = _scanner({}, db=db)                      # fresh process, empty memory
    asyncio.run(reborn._restore())
    assert reborn.record()["n"] == 1 and "x" in reborn._closed_ids


def test_restricted_live_pass_matches_the_full_computation():
    """detect_live only computes the last few bars; those bars must be identical to a full pass."""
    for seed in (1, 2, 3):
        ctx = Ctx(walk(450, seed=seed, drift=0.0006))
        full = signal_masks(ctx)
        start = ctx.n - 14
        part = signal_masks(ctx, start=start)
        for setup in full:
            for side in (0, 1):
                assert (full[setup][side][start:] == part[setup][side][start:]).all(), (setup, side, seed)


def test_large_json_is_gzip_compressed_for_mobile_data_plans():
    """The scanner snapshot is ~120 KB of JSON polled every few seconds; it must travel compressed.

    Deliberately does NOT run the app's lifespan (no ``with`` block): booting the real app here would
    start the engine and feeds inside the shared module-level app and leak that state into other tests.
    """
    from fastapi.testclient import TestClient
    from starlette.middleware.gzip import GZipMiddleware

    import api.app as appmod

    assert any(m.cls is GZipMiddleware for m in appmod.app.user_middleware), "gzip middleware not installed"
    c = TestClient(appmod.app)
    plain = c.get("/openapi.json", headers={"accept-encoding": "identity"})
    res = c.get("/openapi.json", headers={"accept-encoding": "gzip"})
    assert plain.status_code == 200 and len(plain.content) > 4000, "need a large body to prove compression"
    assert res.headers.get("content-encoding") == "gzip"
    assert int(res.headers["content-length"]) < len(plain.content) / 2


def test_edge_lab_matrix_covers_every_setup_market_and_side_with_a_baseline():
    series = {("XAUUSD", "H1"): walk(500, seed=31, drift=0.0008), ("EURUSD", "H1"): walk(500, seed=32),
              ("XAUUSD", "H4"): walk(500, seed=33)}
    for rows in series.values():
        for r in rows:
            r["time"] -= 800 * H

    async def emit(ch, payload):
        pass

    sc = ChartScanner(_FM(series), ["XAUUSD", "EURUSD"], ["H1", "H4"], emit, interval_s=2)
    asyncio.run(sc.scan_once())
    e = sc.edge_matrix("H1")
    assert e["symbols"] == ["EURUSD", "XAUUSD"] and e["timeframe"] == "H1"          # H4-only data does not leak in
    from scanner.core import SETUP_LABELS
    assert [s["key"] for s in e["setups"]] == list(SETUP_LABELS)
    cell = e["cells"]["XAUUSD"]["range_breakout"]["L"]
    assert {"n", "hitRate", "ci95", "expectancyR", "baselineHitRate", "edgeR", "verdict"} <= set(cell)
    assert cell["baselineHitRate"] is not None and 0 <= cell["baselineHitRate"] <= 1
    pooled_n = e["pooled"]["range_breakout"]["L"]["n"]
    assert pooled_n == sum(e["cells"][s]["range_breakout"]["L"]["n"] for s in e["symbols"])   # pooled = sum of markets
    assert "stop 1.5 ATR" in e["tradeDefinition"] and sc.edge_matrix("D1")["symbols"] == []
