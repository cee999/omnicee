"""Chart scanner: no-lookahead property, detector behaviour, honest statistics."""

from __future__ import annotations

import asyncio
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
