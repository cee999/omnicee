"""A signal that reaches its own stop or target is recorded as a closed trade, once."""

from __future__ import annotations

import asyncio
import time

import pytest

from orchestrator.lifecycle import ActiveSignal, SignalLifecycle, active_from_doc
from tests.test_learning_loop import _wired_engine

NOW = 10_000_000
VIEW = {"now_ms": NOW, "recorded_ids": set()}


def _lc(sig):
    lc = SignalLifecycle(max_age_ms=24 * 3_600_000)
    lc.register(sig)
    return lc


def _long(**kw):
    base = {"signal_id": "s1", "symbol": "X", "direction": "LONG", "stop": 99.0, "target": 103.0,
            "emitted_ms": NOW - 1000, "risk_pct": 0.5, "entry": 100.0}
    return ActiveSignal(**{**base, **kw})


# ------------------------------------------------------------ lifecycle.settle
def test_stop_is_minus_one_r():
    s = _lc(_long()).settle("X", price=98.5, bars=[], **VIEW)
    assert (s.outcome, s.r) == ("LOSS", -1.0)


def test_target_is_the_signals_reward_to_risk():
    s = _lc(_long()).settle("X", price=103.2, bars=[], **VIEW)
    assert (s.outcome, s.r) == ("WIN", 3.0)  # 3 up for 1 risked


def test_short_side():
    lc = _lc(_long(direction="SHORT", stop=101.0, target=97.0))
    assert lc.settle("X", price=96.9, bars=[], **VIEW).outcome == "WIN"
    lc = _lc(_long(direction="SHORT", stop=101.0, target=97.0))
    assert lc.settle("X", price=101.1, bars=[], **VIEW).outcome == "LOSS"


def test_both_levels_in_the_bars_scores_the_loss():
    bars = [(NOW - 500, 104.0, 98.0)]  # high above target AND low below stop
    assert _lc(_long()).settle("X", price=100.0, bars=bars, **VIEW).outcome == "LOSS"


def test_bars_before_emission_do_not_count():
    bars = [(NOW - 5000, 110.0, 90.0)]
    assert _lc(_long()).settle("X", price=100.0, bars=bars, **VIEW) is None


def test_settling_removes_the_signal_so_it_records_once():
    lc = _lc(_long())
    assert lc.settle("X", price=98.0, bars=[], **VIEW) is not None
    assert lc.settle("X", price=98.0, bars=[], **VIEW) is None and lc.active("X") is None


def test_unknown_entry_gives_no_r_for_a_win_but_a_loss_is_still_minus_one():
    assert _lc(_long(entry=None)).settle("X", price=104.0, bars=[], **VIEW).r is None
    assert _lc(_long(entry=None)).settle("X", price=98.0, bars=[], **VIEW).r == -1.0


@pytest.mark.parametrize("view", [{"now_ms": NOW + 48 * 3_600_000, "recorded_ids": set()},
                                  {"now_ms": NOW, "recorded_ids": {"s1"}}])
def test_expiry_and_already_recorded_are_not_trade_results(view):
    assert _lc(_long()).settle("X", price=90.0, bars=[], **view) is None


def test_entry_survives_a_restart():
    sig = active_from_doc({"id": "s1", "symbol": "X", "action": "LONG", "timestamp": NOW,
                           "stopLoss": {"price": 99}, "targets": [{"price": 103}],
                           "entry": {"midPoint": 100}})
    assert sig.entry == 100.0


# ------------------------------------------------------------------ the engine
def _setup(db, **kw):
    eng = _wired_engine(db, fresh=True)
    price = eng._build_snapshot("EURUSD").primary().candles[-1].close
    eng.lifecycle.register(ActiveSignal("sig-a", "EURUSD", "LONG", emitted_ms=int(time.time() * 1000) - 1000,
                                        risk_pct=0.5, **{"stop": price * 2, "target": None, "entry": price, **kw}))
    return eng, price


def _cycle(eng):
    return asyncio.run(eng._analyze_symbol("EURUSD", []))


def test_a_stopped_signal_is_recorded_and_feeds_the_breaker(db):
    eng, _ = _setup(db)
    _cycle(eng)
    [row] = db.get_outcomes(10)
    assert (row["signalId"], row["outcome"], row["pnlR"], row["source"]) == ("sig-a", "LOSS", -1.0, "auto")
    assert row["pnlPct"] == -0.5
    assert eng.drawdown.consec_loss == 1 and eng._outcomes[0]["signalId"] == "sig-a"
    assert eng.lifecycle.active("EURUSD") is None
    assert any(r["kind"] == "outcome_auto" for r in eng.audit.tail(50))


def test_a_target_hit_is_a_win_with_its_r(db):
    eng, price = _setup(db, stop=price_floor(), target=None)
    eng.lifecycle.register(ActiveSignal("sig-a", "EURUSD", "LONG", emitted_ms=int(time.time() * 1000) - 1000,
                                        stop=price * 0.5, target=price * 0.9, entry=price * 0.7, risk_pct=1.0))
    _cycle(eng)
    [row] = db.get_outcomes(10)
    assert row["outcome"] == "WIN" and row["pnlR"] == pytest.approx(1.0, abs=0.01)


def test_it_is_counted_once_across_cycles(db):
    eng, _ = _setup(db)
    _cycle(eng)
    _cycle(eng)
    assert len(db.get_outcomes(10)) == 1 and eng.drawdown.consec_loss == 1


def test_a_store_failure_is_retried_not_lost(db, monkeypatch):
    eng, _ = _setup(db)
    real = db.save_outcome
    monkeypatch.setattr(db, "save_outcome", lambda doc: (None, False))
    _cycle(eng)
    assert len(eng._pending_outcomes) == 1 and db.get_outcomes(10) == []
    monkeypatch.setattr(db, "save_outcome", real)
    asyncio.run(eng._flush_pending_outcomes())
    asyncio.run(eng._flush_pending_outcomes())
    assert len(db.get_outcomes(10)) == 1 and eng._pending_outcomes == [] and eng.drawdown.consec_loss == 1


def test_an_outcome_already_reported_elsewhere_does_not_count_twice(db):
    eng, _ = _setup(db)
    db.save_outcome({"signalId": "sig-a", "outcome": "LOSS", "symbol": "EURUSD"})
    _cycle(eng)
    assert len(db.get_outcomes(10)) == 1
    assert eng.drawdown.consec_loss == 0  # the first reporter's route owns the breaker update


def price_floor():
    return 0.0001
