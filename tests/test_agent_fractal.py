"""FractalAgent: direction must not depend on which way the market is facing.

The FRAMA read used `price > frama` else bearish. In a strong trend the smoothing
factor is clipped to 1.0, the average equals the last close, the comparison is a
tie, and the tie counted as BEARISH: +8 to SHORT in every strong trend, including
uptrends. (The Node original had the same tie, and also gated the read on the
FRAMA speed, which the port had hard-coded away.)"""

from __future__ import annotations

import time

import numpy as np
import pytest

from agents.base import AgentContext
from agents.fractal import FractalAgent, _frama
from contracts.market import Candle, MarketSnapshot, Series
from contracts.signals import Direction
from features.regime import classify_regime

TF_MS = {"M15": 900_000, "H1": 3_600_000, "H4": 14_400_000}


def _series(tf: str, closes: np.ndarray) -> Series:
    n = len(closes)
    t0 = int(time.time() * 1000) - n * TF_MS[tf]
    prev = np.r_[closes[0], closes[:-1]]
    hi, lo = np.maximum(prev, closes) * 1.0002, np.minimum(prev, closes) * 0.9998
    return Series(symbol="EURUSD", timeframe=tf, candles=[
        Candle(time=t0 + i * TF_MS[tf], open=float(prev[i]), high=float(hi[i]), low=float(lo[i]),
               close=float(closes[i]), volume=500.0) for i in range(n)])


def _vote(closes: np.ndarray):
    snap = MarketSnapshot(symbol="EURUSD", series={tf: _series(tf, closes) for tf in TF_MS}, source="t")
    s = snap.primary()
    return FractalAgent().evaluate(AgentContext(snapshot=snap, regime=classify_regime(s.high, s.low, s.close)))


def _walk(seed: int, drift: float, n: int = 250) -> np.ndarray:
    return 1.1 * np.exp(np.cumsum(np.random.default_rng(seed).normal(drift, 6e-4, n)))


def _mirror(closes: np.ndarray) -> np.ndarray:
    """The same market upside-down in log space."""
    return np.exp(2 * np.log(closes[0]) - np.log(closes))


# ------------------------------------------------------------------ the indicator
def test_frama_returns_value_and_speed():
    out = _frama(np.linspace(1.0, 1.1, 100))
    assert out is not None
    frama, alpha = out
    assert alpha == 1.0                         # a straight line: the fastest setting
    assert frama == pytest.approx(1.1)          # ... where the average IS the last close


def test_frama_is_slow_in_a_choppy_market():
    choppy = 1.1 + 0.001 * (-1.0) ** np.arange(100)
    _, alpha = _frama(choppy)
    assert alpha <= 0.1


def test_frama_needs_history_and_range():
    assert _frama(np.full(100, 1.1)) is None    # no range at all
    assert _frama(np.linspace(1, 1.1, 20)) is None


# ------------------------------------------------------------------ the vote
@pytest.mark.parametrize("seed", range(1, 13))
def test_the_vote_flips_sign_with_the_market(seed):
    for drift in (0.0004, -0.0004, 0.0):
        market = _walk(seed, drift)
        a, b = _vote(market), _vote(_mirror(market))
        assert a.score == pytest.approx(-b.score, abs=1e-3), (seed, drift, a.evidence, b.evidence)


@pytest.mark.parametrize("seed", range(1, 13))
def test_a_strong_trend_is_never_voted_against(seed):
    assert _vote(_walk(seed, 0.0004)).direction is not Direction.SHORT
    assert _vote(_walk(seed, -0.0004)).direction is not Direction.LONG


def test_a_frama_that_tracks_price_adds_nothing_to_either_side():
    up = _vote(np.linspace(1.0, 1.2, 250))      # alpha = 1: FRAMA == price
    assert "FRAMA is tracking price" in " ".join(up.evidence)
    assert "price below FRAMA" not in up.evidence and "price above FRAMA" not in up.evidence


def test_a_slow_frama_trims_the_edge_instead_of_voting():
    vote = _vote(1.1 + 0.001 * (-1.0) ** np.arange(250))
    assert any("FRAMA slow" in e for e in vote.evidence)
    assert not any(e in ("price above FRAMA", "price below FRAMA") for e in vote.evidence)


def test_slow_mode_scales_the_vote_by_exactly_a_tenth(monkeypatch):
    # Same market, same everything else: only FRAMA's speed differs.
    market = _walk(3, 0.0004)
    scores = {}
    for label, alpha in (("medium", 0.3), ("slow", 0.05)):
        monkeypatch.setattr("agents.fractal._frama", lambda closes, period=16, a=alpha: (float(closes[-1]), a))
        scores[label] = _vote(market).score
    assert scores["medium"] > 0.5
    assert scores["slow"] == pytest.approx(scores["medium"] * 0.9, rel=1e-3)
