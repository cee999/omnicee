"""Walk-forward: the split and the 'recent' window must be chronological, whatever
order the caller supplies (the database hands back newest-first)."""

from __future__ import annotations

import pytest

from ensemble.validation import walk_forward


def _history(pnl: list[float]) -> list[dict]:
    """Oldest first: trade i closed at time i+1."""
    return [{"closedAt": i + 1, "pnlR": p} for i, p in enumerate(pnl)]


# 30 good trades, then 10 bad ones: a strategy that has just stopped working.
DEGRADING = [1.0 + 0.01 * i for i in range(30)] + [-1.0 - 0.01 * i for i in range(10)]


def test_order_of_input_does_not_change_the_result():
    oldest_first = _history(DEGRADING)
    newest_first = list(reversed(oldest_first))      # what db.get_outcomes returns
    assert walk_forward(newest_first) == walk_forward(oldest_first)


def test_a_recent_collapse_is_seen_as_recent():
    out = walk_forward(list(reversed(_history(DEGRADING))))
    assert out["degradation"]["degrading"] is True
    assert out["degradation"]["recentWinRate"] == 0.0     # the LAST 10 trades lost
    assert out["degradation"]["previousWinRate"] == 1.0
    assert out["needsRecalibration"] and out["penalty"] == 10
    assert out["inSample"]["count"] == 28 and out["outOfSample"]["count"] == 12


def test_a_strategy_that_started_badly_and_improved_is_not_degrading():
    improving = list(reversed(DEGRADING))                 # bad first, good last
    out = walk_forward(list(reversed(_history(improving))))
    assert out["degradation"]["degrading"] is False
    assert out["degradation"]["recentWinRate"] == 1.0


def test_rows_without_a_timestamp_keep_their_given_order():
    rows = [{"pnlR": p} for p in DEGRADING]               # assumed already oldest-first
    assert walk_forward(rows)["degradation"]["recentWinRate"] == 0.0


def test_too_few_outcomes_is_non_blocking():
    out = walk_forward(_history([1.0] * 19))
    assert out == {"sufficient": False, "wfe": None, "robust": False, "needsRecalibration": False,
                   "penalty": 0, "note": "19/20 outcomes", "adjustments": {}}


def test_steady_edge_is_robust():
    steady = [1.0 if i % 3 else -0.5 for i in range(60)]
    out = walk_forward(_history(steady))
    assert out["sufficient"] and out["robust"] and out["penalty"] == 0


def test_losing_in_sample_is_never_robust():
    out = walk_forward(_history([-1.0 if i % 2 else 0.4 for i in range(40)]))
    assert out["wfe"] == 0.0 and not out["robust"]


@pytest.mark.parametrize("n", [20, 40])
def test_oos_window_is_30_percent(n):
    out = walk_forward(_history([1.0 if i % 2 else -0.3 for i in range(n)]))
    assert out["outOfSample"]["count"] == n - int(n * 0.7)
