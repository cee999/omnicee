import contextlib

import numpy as np
import pytest

from scanner.core import RR_T1
from scanner.edge import FDR, benjamini_hochberg, edge_report, p_value


def _results(n, hit_rate, rng, loss=-1.0):
    return [RR_T1 if rng.random() < hit_rate else loss for _ in range(n)]


def _entry(events, base_hit=0.3, rng=None, n_base=400):
    rng = rng or np.random.default_rng(0)
    base = {"L": _results(n_base, base_hit, rng), "S": _results(n_base, base_hit, rng)}
    return {"study": {"events": events, "base": base}}


def test_p_value_is_small_for_a_real_excess_and_large_for_noise():
    assert p_value(40, 60, 0.30) < 1e-6
    assert p_value(18, 60, 0.30) > 0.4
    assert p_value(5, 10, None) is None


def test_benjamini_hochberg_matches_the_textbook_example():
    p = [0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205, 0.212, 0.216]
    assert benjamini_hochberg(p, q=0.05) == [True, True, False, False, False, False, False, False, False, False]
    assert benjamini_hochberg([], q=0.05) == []


def test_a_real_edge_survives_and_is_marked_stable():
    rng = np.random.default_rng(1)
    cache = {("XAUUSD", "H1"): _entry({"range_breakout:L": _results(80, 0.65, rng)}, 0.30, rng)}
    rep = edge_report(cache)
    cell = rep["cells"][0]
    assert cell["survivor"] and cell["stable"] and cell["verdict"] == "supportive"
    assert rep["family"]["survivors"] == 1


def test_pure_noise_across_many_cells_rarely_survives_even_when_many_look_good():
    rng = np.random.default_rng(7)
    cache = {}
    for s in range(8):
        for tf in ("M15", "H1", "H4", "D1"):
            events = {f"setup{k}:{side}": _results(40, 0.30, rng) for k in range(8) for side in ("L", "S")}
            cache[(f"SYM{s}", tf)] = _entry(events, 0.30, rng)
    rep = edge_report(cache)
    fam = rep["family"]
    assert fam["tested"] == 8 * 4 * 16
    assert fam["looksGood"] >= 1                      # luck alone produces apparent winners
    assert fam["survivors"] <= max(1, int(fam["tested"] * FDR * 0.5))
    assert fam["survivors"] < fam["looksGood"] + 1


def test_an_edge_that_only_worked_in_the_first_half_is_not_a_survivor():
    rng = np.random.default_rng(3)
    early = [RR_T1] * 38 + [-1.0] * 2          # great first half
    late = [-1.0] * 30 + [RR_T1] * 10          # poor second half
    cache = {("EURUSD", "H1"): _entry({"level_bounce:L": early + late}, 0.30, rng)}
    cell = edge_report(cache)["cells"][0]
    assert cell["stable"] is False and cell["survivor"] is False


def test_cells_with_too_few_trades_are_counted_but_not_tested():
    rng = np.random.default_rng(5)
    cache = {("BTCUSDT", "H4"): _entry({"range_breakout:L": _results(8, 0.9, rng)}, 0.30, rng)}
    rep = edge_report(cache)
    assert rep["cells"] == [] and rep["family"]["tooFewTrades"] == 1 and rep["family"]["tested"] == 0


def test_pooled_view_combines_markets():
    rng = np.random.default_rng(9)
    ev = lambda: {"range_breakout:L": _results(30, 0.5, rng)}  # noqa: E731
    cache = {("XAUUSD", "H1"): _entry(ev(), 0.3, rng), ("EURUSD", "H1"): _entry(ev(), 0.3, rng)}
    pooled = edge_report(cache)["pooled"]
    assert pooled and pooled[0]["symbol"] == "ALL" and pooled[0]["n"] == 60


@pytest.mark.parametrize("bad", [0, -1])
def test_p_value_handles_empty_samples(bad):
    assert p_value(0, bad, 0.3) is None


def test_study_events_never_overlap_in_time():
    """Each counted trade must have its full holding period to itself."""
    import numpy as np

    from scanner import core

    calls: list[int] = []
    ctx = type("C", (), {})()
    masks = {"x": (np.array([True] * 100), np.zeros(100, dtype=bool))}
    orig_masks, orig_sim = core.signal_masks, core.simulate
    core.signal_masks = lambda c: masks
    core.simulate = lambda c, i, d: (calls.append(i) or 1.0) if d == 1 else None
    try:
        ctx.n, ctx.t, ctx.c, ctx.atr = 100, np.arange(100), np.ones(100), np.ones(100)
        with contextlib.suppress(Exception):  # only the event collection matters here
            core.study_series(ctx)
    finally:
        core.signal_masks, core.simulate = orig_masks, orig_sim
    longs = [i for i in calls if i is not None]
    assert longs[:4] == [0, core.HORIZON, 2 * core.HORIZON, 3 * core.HORIZON]
