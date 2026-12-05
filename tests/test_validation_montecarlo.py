"""Monte Carlo validator. Outcomes are in R (multiples of the initial risk), so
`expectedR` is comparable with the +0.3R gate. Deterministic price paths make
the expected answers exact."""

from __future__ import annotations

import numpy as np
import pytest

from ensemble.validation import _BLOCK, _log_steps, monte_carlo_validate

N = 120


def _trend(per_bar: float) -> list[float]:
    """Constant-return series: every bootstrap draw is identical, so paths are deterministic."""
    return (1.10 * np.exp(per_bar * np.arange(N))).tolist()


def _run(per_bar, direction, stop_pct, targets_pct, **kw):
    closes = _trend(per_bar)
    entry = closes[-1]
    sign = 1 if direction == "LONG" else -1
    return monte_carlo_validate(
        {"close": closes}, direction, entry, entry * (1 - sign * stop_pct),
        [entry * (1 + sign * t) for t in targets_pct], simulations=300, seed=1, **kw)


def test_a_trade_that_always_reaches_a_2r_target_is_worth_2r_and_approved():
    out = _run(0.001, "LONG", 0.01, [0.02])
    assert out["winProbability"] == pytest.approx(1.0, abs=1e-3)
    assert out["expectedR"] == pytest.approx(2.0, abs=1e-2)   # was ~0.004: price return, not R
    assert out["approved"] and out["penalty"] == 0 and out["riskOfRuin"] == 0.0


def test_a_trade_that_always_hits_its_stop_is_minus_1r_and_rejected():
    out = _run(-0.001, "LONG", 0.01, [0.02])
    assert out["winProbability"] == 0.0
    assert out["expectedR"] == pytest.approx(-1.0, abs=1e-6)
    assert not out["approved"] and out["riskOfRuin"] == 1.0 and out["penalty"] >= 5


def test_short_side_mirrors_long():
    assert _run(-0.001, "SHORT", 0.01, [0.02])["expectedR"] == pytest.approx(2.0, abs=1e-2)
    assert _run(0.001, "SHORT", 0.01, [0.02])["expectedR"] == pytest.approx(-1.0, abs=1e-6)


def test_the_nearest_target_is_the_one_traded():
    out = _run(0.001, "LONG", 0.01, [0.03, 0.01])   # 1R is nearer than 3R, order irrelevant
    assert out["expectedR"] == pytest.approx(1.0, abs=1e-2)


def test_expectancy_gate_is_in_r_not_in_price_percent():
    # Wins 100% at +2R. With a 2.5R bar the trade must fail on expectancy alone.
    out = _run(0.001, "LONG", 0.01, [0.02], min_expected_r=2.5)
    assert not out["approved"]


def test_drawdown_is_zero_on_a_path_that_never_goes_against_the_trade():
    assert _run(0.001, "LONG", 0.01, [0.02])["maxDrawdownPct"] == 0.0
    assert _run(-0.001, "LONG", 0.01, [0.02])["maxDrawdownPct"] > 0.0


def test_same_seed_gives_identical_results():
    rng = np.random.default_rng(3)
    closes = (1.10 * np.exp(np.cumsum(rng.normal(0, 5e-4, 300)))).tolist()
    e = closes[-1]
    args = ({"close": closes}, "LONG", e, e - 0.003, [e + 0.006])
    assert monte_carlo_validate(*args, simulations=500, seed=9) == monte_carlo_validate(*args, simulations=500, seed=9)


@pytest.mark.parametrize("closes", [[1.1] * 49, []])
def test_too_little_data_is_non_blocking_and_says_so(closes):
    out = monte_carlo_validate({"close": closes}, "LONG", 1.1, 1.09, [1.12])
    assert out["approved"] and out["winProbability"] is None and out["simulations"] == 0


def test_no_targets_or_bad_levels_do_not_simulate():
    c = {"close": _trend(0.001)}
    assert monte_carlo_validate(c, "LONG", 1.2, 1.19, [])["simulations"] == 0
    assert monte_carlo_validate(c, "LONG", 1.2, 1.2, [1.21])["note"] == "zero risk distance"


# ---- the return models themselves
def test_block_bootstrap_keeps_volatility():
    # Averaging each block into one step would cut volatility by sqrt(5) and understate risk.
    rng = np.random.default_rng(0)
    log_ret = rng.normal(0, 1e-3, 500)
    steps = _log_steps("block", 400, 200, np.random.default_rng(1), log_ret=log_ret, drift=0.0, sigma=1e-3)
    assert steps.shape == (400, 200)
    assert steps.std() == pytest.approx(log_ret.std(), rel=0.05)


def test_block_bootstrap_copies_real_consecutive_returns():
    log_ret = np.arange(100, dtype=float)             # each value is its own index
    steps = _log_steps("block", 50, 10, np.random.default_rng(2), log_ret=log_ret, drift=0.0, sigma=0.0)
    first_block = steps[:, :_BLOCK]
    assert np.all(np.diff(first_block, axis=1) == 1.0)  # consecutive, in order


def test_gbm_has_no_ito_correction_on_a_log_drift():
    steps = _log_steps("gbm", 5000, 200, np.random.default_rng(4), log_ret=np.zeros(2), drift=0.0, sigma=0.02)
    assert abs(steps.mean()) < 5e-5                    # an Ito term would sit at -2e-4
