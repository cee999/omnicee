"""No agent may lean one way on its own.

Flip a market upside-down in log space (every up-move becomes the same-sized
down-move) and each agent's vote should flip sign. Averaged over many markets the
two votes must cancel. A systematic lean shows up as a non-zero mean: it is how
FractalAgent's +8 'price below FRAMA' tie on every strong trend was found (mean
-0.31 against < 0.015 for every other agent)."""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest

from agents.base import AgentContext, run_agents
from agents.registry import build_agents
from contracts.market import Candle, MarketSnapshot, Series
from features.regime import classify_regime

TF_MS = {"M15": 900_000, "H1": 3_600_000, "H4": 14_400_000}
SEEDS = range(1, 9)
DRIFTS = (0.0004, -0.0004, 0.0)


def _market(seed: int, drift: float, mirror: bool) -> MarketSnapshot:
    series = {}
    for k, tf in enumerate(TF_MS):
        r = np.random.default_rng(seed * 10 + k)
        n = 250
        lc = np.log(1.1) + np.cumsum(r.normal(drift, 6e-4, n))
        spread = np.abs(r.normal(0, 4e-4, n))
        close, open_ = np.exp(lc), np.exp(np.r_[lc[0], lc[:-1]])
        high = np.maximum.reduce([np.exp(lc + spread), open_, close])
        low = np.minimum.reduce([np.exp(lc - spread), open_, close])
        volume = r.uniform(100, 1000, n)
        if mirror:
            flip = lambda p: np.exp(2 * np.log(1.1) - np.log(p))  # noqa: E731
            open_, close, high, low = flip(open_), flip(close), flip(low), flip(high)
        t0 = int(time.time() * 1000) - n * TF_MS[tf]
        series[tf] = Series(symbol="EURUSD", timeframe=tf, candles=[
            Candle(time=t0 + i * TF_MS[tf], open=float(open_[i]), high=float(high[i]), low=float(low[i]),
                   close=float(close[i]), volume=float(volume[i])) for i in range(n)])
    return MarketSnapshot(symbol="EURUSD", series=series, source="t", last_tick_ms=int(time.time() * 1000))


def _votes(snap: MarketSnapshot) -> dict[str, float]:
    s = snap.primary()
    ctx = AgentContext(snapshot=snap, regime=classify_regime(s.high, s.low, s.close))
    return {v.agent: v.score for v in asyncio.run(run_agents(build_agents(), ctx, 10_000))}


@pytest.fixture(scope="module")
def asymmetry() -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for seed in SEEDS:
        for drift in DRIFTS:
            a, b = _votes(_market(seed, drift, False)), _votes(_market(seed, drift, True))
            for agent in a:
                out.setdefault(agent, []).append(a[agent] + b[agent])
    return out


def test_every_registered_agent_was_measured(asymmetry):
    assert set(asymmetry) == {a.name for a in build_agents()}


@pytest.mark.parametrize("agent", [a.name for a in build_agents()])
def test_agent_has_no_directional_lean(asymmetry, agent):
    lean = float(np.mean(asymmetry[agent]))
    assert abs(lean) < 0.05, f"{agent} leans {'long' if lean > 0 else 'short'} by {lean:+.3f} on mirrored markets"
