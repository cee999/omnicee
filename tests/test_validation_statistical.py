"""Statistical validator: the p-values must be calibrated. On pure noise a 5% test
should fire about 5% of the time; the old variance-ratio fired 26% of the time and
the old Ljung-Box p-value was the wrong distribution."""

from __future__ import annotations

import numpy as np
import pytest

from ensemble.validation import _chi2_sf_5, _ljung_box, _variance_ratio, statistical_validate

TRIALS, N = 1500, 300


def _noise_rate(test) -> float:
    rng = np.random.default_rng(0)
    return sum(test(rng.standard_normal(N))[1] < 0.05 for _ in range(TRIALS)) / TRIALS


@pytest.mark.parametrize("q,p", [(6.0, 0.30622), (11.0705, 0.05), (15.0863, 0.01), (20.5150, 0.001), (30.0, 1.474858e-5)])
def test_chi2_5dof_tail_matches_published_values(q, p):
    assert _chi2_sf_5(q) == pytest.approx(p, rel=2e-3)


def test_chi2_tail_matches_scipy_everywhere():
    stats = pytest.importorskip("scipy.stats")
    for q in np.linspace(0.01, 60, 400):
        assert _chi2_sf_5(float(q)) == pytest.approx(float(stats.chi2.sf(q, 5)), rel=1e-9, abs=1e-12)
    assert _chi2_sf_5(0.0) == 1.0 and _chi2_sf_5(-3.0) == 1.0


def test_ljung_box_false_positive_rate_is_nominal():
    assert 0.035 <= _noise_rate(_ljung_box) <= 0.065


def test_variance_ratio_false_positive_rate_is_nominal():
    assert 0.035 <= _noise_rate(_variance_ratio) <= 0.065


def _ar1(phi: float, n: int = 600, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    e, x = rng.standard_normal(n), np.zeros(n)
    for i in range(1, n):
        x[i] = phi * x[i - 1] + e[i]
    return x


def test_ljung_box_detects_serial_correlation():
    assert _ljung_box(_ar1(0.4))[1] < 1e-6
    assert _ljung_box(_ar1(0.0))[1] > 0.01


def test_variance_ratio_separates_momentum_from_mean_reversion():
    vr_mom, p_mom = _variance_ratio(_ar1(0.3))
    vr_rev, p_rev = _variance_ratio(_ar1(-0.3))
    assert vr_mom > 1 and p_mom < 0.05
    assert vr_rev < 1 and p_rev < 0.05


def test_validator_contract_on_a_random_walk():
    rng = np.random.default_rng(5)
    closes = (1.10 * np.exp(np.cumsum(rng.normal(0, 5e-4, 300)))).tolist()
    a = statistical_validate({"close": closes}, "LONG", 80)
    assert a["total"] == 10 and len(a["tests"]) == 10
    assert a["approved"] == (a["passed"] >= 5)
    assert a == statistical_validate({"close": closes}, "LONG", 80)      # deterministic
    if not a["approved"]:
        assert a["penalty"] == min(15, (5 - a["passed"]) * 3)


def test_too_few_bars_is_non_blocking():
    out = statistical_validate({"close": [1.1] * 49}, "LONG", 80)
    assert out["approved"] and out["passed"] == 0 and "non-blocking" in out["note"]
