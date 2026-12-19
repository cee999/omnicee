"""The backtest must be unable to flatter itself: costs paid, stop wins ties, no peeking."""

from __future__ import annotations

import asyncio
import random

import pytest

from backtest.data import HigherTimeframe, load_csv, resample
from backtest.run import run_backtest
from backtest.sim import Trade, bootstrap_ci, metrics, r_multiple, simulate_trade, verdict_text

MIN = 60_000


def bar(t, o, h, lo, c):
    return {"time": t, "open": o, "high": h, "low": lo, "close": c, "volume": 1.0}


# ------------------------------------------------------------------ simulation
def test_long_hits_target_and_pays_costs_both_ways():
    fill, reason, exit_price, held = simulate_trade(
        "LONG", [bar(0, 100, 101, 99.5, 100.5), bar(1, 100.5, 104, 100, 103)],
        fill_open=100.0, stop=99.0, target=103.0, cost_frac=0.002, max_hold=10)
    assert (reason, held) == ("target", 2)
    assert fill == pytest.approx(100.1)           # paid up on the way in
    assert exit_price == pytest.approx(102.897)   # gave some back on the way out
    assert r_multiple("LONG", fill, 99.0, exit_price) == pytest.approx(2.797 / 1.1, rel=1e-3)


def test_zero_cost_target_is_exactly_the_planned_reward_to_risk():
    fill, _, exit_price, _ = simulate_trade("LONG", [bar(0, 100, 104, 99.5, 103)],
                                            fill_open=100.0, stop=99.0, target=103.0, cost_frac=0.0, max_hold=5)
    assert r_multiple("LONG", fill, 99.0, exit_price) == pytest.approx(3.0)


def test_a_bar_touching_both_levels_is_scored_as_the_stop():
    _, reason, _, _ = simulate_trade("LONG", [bar(0, 100, 105, 98, 101)],
                                     fill_open=100.0, stop=99.0, target=103.0, cost_frac=0.0, max_hold=5)
    assert reason == "stop"
    _, reason, _, _ = simulate_trade("SHORT", [bar(0, 100, 102, 96, 99)],
                                     fill_open=100.0, stop=101.0, target=97.0, cost_frac=0.0, max_hold=5)
    assert reason == "stop"


def test_short_side_and_costs_move_against_the_trader():
    fill, reason, exit_price, _ = simulate_trade("SHORT", [bar(0, 100, 100.5, 96, 97)],
                                                 fill_open=100.0, stop=101.0, target=97.0, cost_frac=0.002, max_hold=5)
    assert reason == "target" and fill < 100.0 and exit_price > 97.0


def test_timeout_closes_at_market_and_an_untakeable_open_is_skipped():
    out = simulate_trade("LONG", [bar(i, 100, 100.4, 99.8, 100.1) for i in range(5)],
                         fill_open=100.0, stop=99.0, target=103.0, cost_frac=0.0, max_hold=3)
    assert out[1] == "timeout" and out[3] == 3
    assert simulate_trade("LONG", [bar(0, 98.5, 99, 98, 98.6)], fill_open=98.5, stop=99.0, target=103.0,
                          cost_frac=0.0, max_hold=3) is None  # opens already through the stop
    assert simulate_trade("LONG", [], fill_open=100.0, stop=99.0, target=103.0, cost_frac=0.0, max_hold=3) is None


# --------------------------------------------------------------------- numbers
def _t(r):
    return Trade(0, "LONG", 1, 0.9, 1.2, 1, "stop", 1, r, 0.6)


def test_metrics_and_drawdown():
    m = metrics([_t(2.0), _t(-1.0), _t(-1.0), _t(-1.0), _t(2.0)])
    assert m["trades"] == 5 and m["winRate"] == 0.4 and m["totalR"] == 1.0
    assert m["maxDrawdownR"] == 3.0 and m["longestLosingStreak"] == 3
    assert m["profitFactor"] == pytest.approx(4 / 3, abs=1e-3)


def test_nothing_is_defaulted_to_zero_when_there_are_no_trades():
    m = metrics([])
    assert m["trades"] == 0 and m["avgR"] is None and m["winRate"] is None


def test_small_samples_are_never_called_an_edge():
    assert verdict_text(metrics([_t(3.0)] * 10)).startswith("NOT PROVEN: only 10 trades")


def test_a_coin_flip_is_not_called_an_edge_and_a_real_edge_is():
    rng = random.Random(1)
    flip = metrics([_t(rng.choice([1.0, -1.0])) for _ in range(200)])
    assert "includes zero" in verdict_text(flip) or "LOSES" in verdict_text(flip)
    edge = metrics([_t(1.0 if rng.random() < 0.7 else -1.0) for _ in range(200)])
    assert verdict_text(edge).startswith("EDGE SHOWN")
    assert bootstrap_ci([1.0]) is None


# ------------------------------------------------------------------------ data
def test_higher_timeframe_never_shows_a_bar_that_has_not_closed():
    base = [bar(i * 15 * MIN, 1, 2, 0.5, 1.5) for i in range(16)]  # four hours of M15
    h1 = HigherTimeframe(base, "H1")
    assert len(h1.closed_by(59 * MIN)) == 0
    assert len(h1.closed_by(60 * MIN)) == 1            # closes exactly at the hour
    assert len(h1.closed_by(119 * MIN)) == 1
    assert len(h1.closed_by(120 * MIN)) == 2


def test_resample_aggregates_ohlc():
    out = resample([bar(0, 1, 3, 1, 2), bar(15 * MIN, 2, 5, 0.5, 4)], 60 * MIN)
    assert out == [{"time": 0, "open": 1, "high": 5, "low": 0.5, "close": 4, "volume": 2.0}]


def test_csv_loads_any_time_format_and_drops_bad_rows_without_repairing(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Time,Open,High,Low,Close,Volume\n"
                 "1700000000,1,2,0.5,1.5,10\n"            # seconds
                 "1700000900000,1.5,2,1,1.2,5\n"           # milliseconds
                 "2023-11-14T22:30:00Z,1.2,1.3,1.1,1.25,3\n"
                 "1700001800,5,1,2,3,1\n"                   # high below low: rejected
                 "1700000000,9,9,9,9,9\n"                   # duplicate time: last one wins
                 "garbage,1,1,1,1,1\n")
    bars, rejected = load_csv(f)
    assert rejected == 2 and [b["time"] for b in bars] == sorted(b["time"] for b in bars)
    assert len(bars) == 3 and bars[0]["open"] == 9


def test_csv_with_missing_columns_says_which(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("time,open,close\n1,1,1\n")
    with pytest.raises(ValueError, match="high"):
        load_csv(f)


# ------------------------------------------------------------------ end to end
def test_a_full_run_on_synthetic_bars_reports_and_stays_honest():
    rng = random.Random(3)
    p, bars = 100.0, []
    for k in range(700):
        o = p
        c = o * (1 + (0.0004 if (k // 200) % 2 == 0 else -0.0004) + rng.gauss(0, 0.0015))
        bars.append(bar(1_700_000_000_000 + k * 900_000, o, max(o, c) * 1.0005, min(o, c) * 0.9995, c))
        p = c
    rep = asyncio.run(run_backtest(bars, "TESTX", "M15", step=4, min_score=60))
    assert rep["analysed"] > 50 and rep["all"]["trades"] == len(rep["trades"])
    assert rep["inSample"]["trades"] + rep["outOfSample"]["trades"] == rep["all"]["trades"]
    assert rep["verdict"].startswith(("NOT PROVEN", "EDGE", "LOSES"))
    assert all(t["fill"] != t["stop"] for t in rep["trades"])


def test_too_little_history_is_refused():
    with pytest.raises(ValueError, match="at least"):
        asyncio.run(run_backtest([bar(i, 1, 1, 1, 1) for i in range(50)], "X", "M15"))
