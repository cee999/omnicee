"""Regression coverage for orchestrator/engine.py.

test_analyze_symbol_does_not_crash exists specifically because the existing
test suite was green (29/29) while `_analyze_symbol` was raising
AttributeError on every symbol in production — `result.regime.get(...)` on
an enum. None of the other tests exercise the orchestrator's full cycle end
to end, so this bug shipped invisibly. This test closes that gap: it drives
`_analyze_symbol` the same way `Orchestrator.run()`'s cycle does, against
realistic seeded candles, and simply asserts it returns without raising.
"""

from __future__ import annotations

import asyncio

import pytest

from config import Settings
from orchestrator.engine import Orchestrator
from services.bus import EventBus
from tests.conftest import make_series


class _StubStore:
    """Minimal stand-in for FeedManager.store — just what _build_snapshot reads."""

    def __init__(self, rows_by_tf: dict[str, list[dict]]) -> None:
        self._rows_by_tf = rows_by_tf
        self.last_prices: dict[str, dict] = {}

    def get(self, symbol: str, timeframe: str) -> list[dict]:
        return self._rows_by_tf.get(timeframe, [])


class _StubFeedManager:
    def __init__(self, store: _StubStore) -> None:
        self.store = store


def _candle_rows(symbol: str, timeframe: str, n: int = 250) -> list[dict]:
    series = make_series(symbol=symbol, timeframe=timeframe, n=n)
    return [
        {"time": c.time, "open": c.open, "high": c.high, "low": c.low,
         "close": c.close, "volume": c.volume, "source": "test", "isClosed": True}
        for c in series.candles
    ]


@pytest.fixture
def orchestrator() -> Orchestrator:
    settings = Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15")
    store = _StubStore({"M15": _candle_rows("EURUSD", "M15")})
    fm = _StubFeedManager(store)
    return Orchestrator(settings, EventBus(), None, fm, None, None, None)


def test_analyze_symbol_does_not_crash(orchestrator: Orchestrator) -> None:
    result = asyncio.run(orchestrator._analyze_symbol("EURUSD", []))
    assert isinstance(result, dict)
    assert "action" in result


def test_analyze_symbol_regime_translation_is_sane(orchestrator: Orchestrator) -> None:
    """The legacy structure/volatility/trend/tradeability dict built from
    the new Regime contract should always be well-formed, whatever regime
    was actually read — this is what line 231's bug silently broke."""
    result = asyncio.run(orchestrator._analyze_symbol("EURUSD", []))
    engines = result.get("engines") or {}
    strategy = engines.get("strategy") or {}
    assert strategy.get("profile") in {
        "TREND_CONTINUATION", "MEAN_REVERSION", "DEFENSIVE_SELECTIVE",
    }
    assert isinstance(strategy.get("confidenceMultiplier"), float)


def test_targets_report_the_pipelines_own_take_profit() -> None:
    # The displayed TP, the signal's R:R and what Monte Carlo tests must be one
    # and the same trade. Previously three invented R-multiples (closing 130% of
    # the position) were shown instead of the pipeline's validated take-profit.
    from contracts.signals import Levels
    from orchestrator.engine import targets_from_levels

    long_lv = Levels(entry=1.1000, stop_loss=1.0950, take_profit=1.1120)
    assert targets_from_levels(long_lv) == [{"price": 1.112, "rr": 2.4, "closePct": 100}]

    short_lv = Levels(entry=1.1000, stop_loss=1.1050, take_profit=1.0900)
    (t,) = targets_from_levels(short_lv)
    assert t["price"] == 1.09 and t["rr"] == short_lv.risk_reward == 2.0
    assert sum(x["closePct"] for x in targets_from_levels(short_lv)) == 100


def test_monte_carlo_uses_configured_thresholds_and_a_skipped_run_carries_no_weight(monkeypatch) -> None:
    # MC_MIN_WIN_PROB / MC_MIN_EXPECTED_R were configurable but never passed on, and a
    # skipped simulation (no score) still voted a 0 with full weight in the ensemble.
    seen: dict = {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return {"approved": True, "simulations": 0, "winProbability": None, "expectedR": None,
                "riskOfRuin": None, "penalty": 0, "note": "skipped"}

    monkeypatch.setattr("orchestrator.engine.monte_carlo_validate", spy)
    settings = Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", MC_MIN_WIN_PROB=0.61, MC_MIN_EXPECTED_R=0.42)
    store = _StubStore({"M15": _candle_rows("EURUSD", "M15")})
    orch = Orchestrator(settings, EventBus(), None, _StubFeedManager(store), None, None, None)
    result = asyncio.run(orch._analyze_symbol("EURUSD", []))

    assert seen["min_win_prob"] == 0.61 and seen["min_expected_r"] == 0.42
    layer = next(x for x in result["engines"]["ensemble"]["layers"] if x["name"] == "monteCarlo")
    assert layer["present"] is False
