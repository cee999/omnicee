"""Closed outcomes -> calibration, walk-forward and the per-symbol gates.

Found in audit: ``Calibrator.fit`` was never called, so ``confidence`` could not
leave ``null``; the calibrator maps a *signed* score through an increasing curve,
which scores a strong short as weak; outcomes carried no symbol, score or pnlR,
so the symbol gates and walk-forward had nothing to read; ``symbol_loss_streak``
and ``trades_last_hour`` were read by gates but never written; and a repeated
POST of the same outcome overwrote it and was counted twice.

These tests use the real ``Database`` class over ``mongomock``.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta

import mongomock
import numpy as np
import pytest

import services.db as dbmod
from config import Settings
from ensemble.calibration import Calibrator, training_pairs
from ensemble.validation import walk_forward
from orchestrator.engine import Orchestrator, consecutive_losses, trades_closed_last_hour
from pipeline import PipelineDeps, analyse
from risk.gates import AccountState
from services.bus import EventBus


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(dbmod, "MongoClient", mongomock.MongoClient)
    return dbmod.Database("mongodb://test", "omnicee_test")


def outcome(result, raw=None, symbol="EURUSD", **extra):
    row = {"outcome": result, "symbol": symbol, **extra}
    if raw is not None:
        row["rawScore"] = raw
    return row


# --------------------------------------------------------------- training_pairs
def test_training_uses_directional_strength_not_the_signed_score():
    scores, wins = training_pairs([outcome("WIN", -0.8), outcome("LOSS", 0.3)])
    assert scores == [0.8, 0.3] and wins == [1, 0]


def test_training_skips_break_even_and_unscored_outcomes():
    rows = [outcome("BE", 0.9), outcome("WIN"), outcome("WIN", None),
            outcome("LOSS", "0.5"), outcome("LOSS", float("nan")), outcome("WIN", True),
            outcome("LOSS", float("inf")), outcome("WIN", 0.6)]
    assert training_pairs(rows) == ([0.6], [1])


# ------------------------------------------------------------ calibrator refit
def _outcomes_with_signal(n=160, seed=3):
    """Win rate rises with strength; half the signals are shorts (negative raw)."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        strength = float(rng.uniform(0.05, 0.95))
        raw = strength if i % 2 == 0 else -strength
        won = rng.uniform() < 0.15 + 0.7 * strength
        out.append({"signalId": f"s{i}", "outcome": "WIN" if won else "LOSS", "rawScore": raw,
                    "symbol": "EURUSD", "closedAt": datetime.now(UTC) - timedelta(minutes=n - i)})
    return out


def _engine(db):
    return Orchestrator(Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15"), EventBus(), db, None,
                        None, None, None)


def _seed(db, rows):
    for r in rows:
        db.save_outcome(dict(r))


def test_calibrator_fits_from_stored_outcomes_and_confidence_is_monotonic(db):
    _seed(db, _outcomes_with_signal())
    eng = _engine(db)
    assert eng.calibrator.is_fitted is False
    asyncio.run(eng._refresh_learning())
    assert eng.calibrator.is_fitted is True
    assert eng.calibrator.report.samples == 160
    lo, hi = eng.calibrator.probability(0.1), eng.calibrator.probability(0.9)
    assert lo < hi


def test_too_few_outcomes_keeps_confidence_null_with_the_reason(db):
    _seed(db, _outcomes_with_signal(n=30))
    eng = _engine(db)
    asyncio.run(eng._refresh_learning())
    assert eng.calibrator.is_fitted is False
    assert eng.calibrator.probability(0.9) is None
    assert "need 80 closed outcomes, have 30" in eng.calibrator.report.reason


def test_unchanged_outcomes_do_not_refit(db, monkeypatch):
    _seed(db, _outcomes_with_signal())
    eng = _engine(db)
    calls = []
    real_fit = eng.calibrator.fit
    monkeypatch.setattr(eng.calibrator, "fit", lambda s, w: calls.append(1) or real_fit(s, w))
    asyncio.run(eng._refresh_learning())
    asyncio.run(eng._refresh_learning())
    assert len(calls) == 1


def test_a_new_outcome_triggers_a_refit(db):
    _seed(db, _outcomes_with_signal())
    eng = _engine(db)
    asyncio.run(eng._refresh_learning())
    before = eng.calibrator.report.samples
    db.save_outcome({"signalId": "late", "outcome": "WIN", "rawScore": 0.7, "symbol": "EURUSD"})
    asyncio.run(eng._refresh_learning())
    assert eng.calibrator.report.samples == before + 1


def test_a_failed_read_does_not_discard_a_fitted_calibration(db, monkeypatch):
    _seed(db, _outcomes_with_signal())
    eng = _engine(db)
    asyncio.run(eng._refresh_learning())
    assert eng.calibrator.is_fitted
    monkeypatch.setattr(db, "get_outcomes", lambda limit=500: [])   # what an outage returns
    asyncio.run(eng._refresh_learning())
    assert eng.calibrator.is_fitted and len(eng._outcomes) == 160


def test_without_a_database_learning_is_a_noop():
    eng = Orchestrator(Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15"), EventBus(), None, None,
                       None, None, None)
    asyncio.run(eng._refresh_learning())
    assert eng._outcomes == [] and eng.calibrator.is_fitted is False


# ------------------------------------------------ calibration sees the strength
class _SpyCalibrator(Calibrator):
    def __init__(self):
        super().__init__()
        self.seen: list[float] = []

    def probability(self, score):
        self.seen.append(score)
        return super().probability(score)


@pytest.mark.parametrize("kind,seed,sign", [("trend", 4, +1), ("down", 2, -1)])
def test_pipeline_asks_the_calibrator_about_strength_not_signed_score(snapshot, kind, seed, sign):
    """Seeds chosen so both a long (+raw) and a short (-raw) reach the calibration stage."""
    spy = _SpyCalibrator()
    deps = PipelineDeps(settings=Settings(NODE_ENV="test"), calibrator=spy)
    res = asyncio.run(analyse(snapshot(kind=kind, seed=seed), deps,
                              account=AccountState(balance=10_000, known=True)))
    raw = res.consensus.raw_score
    assert raw * sign > 0, "fixture no longer produces the intended direction"
    assert spy.seen == [pytest.approx(abs(raw))]


# ------------------------------------------------------------- gate inputs
def test_loss_streak_counts_newest_first_and_stops_at_a_win():
    rows = [outcome("LOSS"), outcome("LOSS"), outcome("WIN"), outcome("LOSS")]
    assert consecutive_losses(rows, "EURUSD") == 2


def test_break_even_neither_extends_nor_ends_a_streak():
    rows = [outcome("LOSS"), outcome("BE"), outcome("LOSS"), outcome("WIN")]
    assert consecutive_losses(rows, "EURUSD") == 2


def test_loss_streak_is_per_symbol_and_ignores_unattributed_rows():
    rows = [outcome("LOSS", symbol="XAUUSD"), outcome("LOSS", symbol=None),
            outcome("LOSS"), outcome("WIN", symbol="XAUUSD")]
    assert consecutive_losses(rows, "EURUSD") == 1
    assert consecutive_losses(rows, "XAUUSD") == 1
    assert consecutive_losses(rows, "GBPUSD") == 0


def test_a_symbol_on_a_three_loss_streak_trips_the_loss_streak_gate():
    from engines.pipeline import institutional_gates
    rows = [outcome("LOSS")] * 3
    g = institutional_gates(
        score=80, rr=2.0, regime={"structure": "DIRECTIONAL", "tradeability": 70},
        risk_approved=True, effective_risk=0.5, consensus=0.8,
        ensemble={"approved": True, "ensembleScore": 70}, learning_action=None,
        symbol_loss_streak=consecutive_losses(rows, "EURUSD"),
        core_directions={"smc": "LONG"}, signal_direction="LONG")
    assert not g["approved"] and any("loss streak 3" in f for f in g["failures"])


def test_trades_last_hour_counts_closed_trades_within_the_hour():
    now = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
    rows = [
        {"closedAt": now - timedelta(minutes=5)},                           # aware, inside
        {"closedAt": (now - timedelta(minutes=59)).replace(tzinfo=None)},  # Mongo-naive, inside
        {"closedAt": now - timedelta(minutes=61)},                          # outside
        {"closedAt": None}, {},                                             # unusable
    ]
    assert trades_closed_last_hour(rows, now) == 2
    assert trades_closed_last_hour([], now) == 0


def test_engine_exposes_trades_last_hour_from_its_outcome_snapshot(db):
    eng = _engine(db)
    eng._outcomes = [{"closedAt": datetime.now(UTC) - timedelta(minutes=10)},
                     {"closedAt": datetime.now(UTC) - timedelta(hours=3)}]
    assert eng.trades_last_hour == 1


# ------------------------------------------------------- walk-forward data
def _wf_rows(n, pnl):
    base = datetime(2027, 1, 1, tzinfo=UTC)
    return [{"closedAt": base + timedelta(hours=i), "pnlR": pnl(i)} for i in range(n)]


def test_walk_forward_ignores_outcomes_without_pnl_r():
    with_pnl = _wf_rows(40, lambda i: 1.0 if i % 3 else -1.0)
    without = [{"closedAt": datetime(2027, 2, 1, tzinfo=UTC) + timedelta(hours=i)} for i in range(200)]
    assert walk_forward(with_pnl + without) == walk_forward(with_pnl)


def test_walk_forward_does_not_count_missing_pnl_r_towards_the_sample():
    rows = [{"closedAt": datetime(2027, 1, 1, tzinfo=UTC) + timedelta(hours=i)} for i in range(60)]
    out = walk_forward(rows, min_samples=20)
    assert out["sufficient"] is False and out["note"] == "0/20 outcomes"


# --------------------------------------------------- outcomes: record once
def test_first_outcome_wins_and_a_repeat_is_not_created_again(db):
    _first, created = db.save_outcome({"signalId": "a", "outcome": "WIN", "symbol": "XAUUSD"})
    second, created_again = db.save_outcome({"signalId": "a", "outcome": "LOSS"})
    assert created is True and created_again is False
    assert second["outcome"] == "WIN" and second["symbol"] == "XAUUSD"
    assert len(db.get_outcomes()) == 1 and db.get_outcomes()[0]["outcome"] == "WIN"


def test_concurrent_duplicate_reports_create_exactly_one_outcome(db):
    results: list[bool] = []
    lock = threading.Lock()

    def report():
        _doc, created = db.save_outcome({"signalId": "race", "outcome": "LOSS"})
        with lock:
            results.append(created)

    threads = [threading.Thread(target=report) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1 and len(results) == 16


def test_get_signal_returns_the_stored_signal_or_none(db):
    db.save_signal({"id": "sig-1", "symbol": "EURUSD", "action": "LONG",
                    "consensus": {"rawScore": 0.7}})
    assert db.get_signal("sig-1")["consensus"]["rawScore"] == 0.7
    assert db.get_signal("missing") is None


def test_a_database_failure_reports_nothing_created(db, monkeypatch):
    class Boom:
        def update_one(self, *a, **k):
            raise RuntimeError("down")
    monkeypatch.setattr(db, "_db", lambda: type("D", (), {"trade_outcomes": Boom()})())
    assert db.save_outcome({"signalId": "x", "outcome": "WIN"}) == (None, False)


# ----------------------------------------------- wiring: values reach the gates
from tests.test_orchestrator import _candle_rows, _StubFeedManager, _StubStore  # noqa: E402


def _wired_engine(db=None, symbol="EURUSD", fresh=False):
    import time
    settings = Settings(SYMBOLS=symbol, TIMEFRAMES="M15")
    rows = _candle_rows(symbol, "M15")
    if fresh:  # re-date the series so its last bar is "now" and passes the staleness check
        shift = int(time.time() * 1000) - 5_000 - rows[-1]["time"]
        rows = [{**r, "time": r["time"] + shift} for r in rows]
    store = _StubStore({"M15": rows})
    return Orchestrator(settings, EventBus(), db, _StubFeedManager(store), None, None, None)


def _spy(monkeypatch, name, result=None):
    """Replace ``orchestrator.engine.<name>`` with a recorder that calls through."""
    import orchestrator.engine as eng_mod
    real = getattr(eng_mod, name)
    calls: list[dict] = []

    def wrapper(*a, **k):
        calls.append(k)
        return real(*a, **k)
    monkeypatch.setattr(eng_mod, name, wrapper)
    return calls


def test_loss_streak_and_hourly_trades_reach_the_gates(monkeypatch):
    eng = _wired_engine()
    now = datetime.now(UTC)
    eng._outcomes = [outcome("LOSS", closedAt=now - timedelta(minutes=m)) for m in (5, 20, 40)]
    gate_calls = _spy(monkeypatch, "institutional_gates")
    gold_calls = _spy(monkeypatch, "evaluate_gold_desk")
    asyncio.run(eng._analyze_symbol("EURUSD", []))
    assert gate_calls[0]["symbol_loss_streak"] == 3
    assert gold_calls[0]["trades_last_hour"] == 3


def test_walk_forward_is_fed_this_symbols_outcomes(monkeypatch):
    eng = _wired_engine()
    eng._outcomes = [outcome("WIN", symbol="EURUSD", pnlR=1.0), outcome("LOSS", symbol="XAUUSD", pnlR=-1.0)]
    seen = []
    import orchestrator.engine as eng_mod
    real = eng_mod.walk_forward
    monkeypatch.setattr(eng_mod, "walk_forward", lambda h, **k: seen.append(h) or real(h, **k))
    asyncio.run(eng._analyze_symbol("EURUSD", []))
    assert [o["symbol"] for o in seen[0]] == ["EURUSD"]


def test_a_cycle_refreshes_outcomes_and_fits_the_calibrator(db):
    _seed(db, _outcomes_with_signal())
    eng = _wired_engine(db)
    eng.fm.resolved_market_rows = lambda: []          # no prices: the cycle exits early
    assert eng.calibrator.is_fitted is False
    asyncio.run(eng.cycle())
    assert eng.calibrator.is_fitted is True and len(eng._outcomes) == 160


def test_a_failing_learning_refresh_does_not_stop_the_cycle(db, monkeypatch, caplog):
    eng = _wired_engine(db)
    eng.fm.resolved_market_rows = lambda: []

    def boom(limit=500):
        raise RuntimeError("mongo exploded")
    monkeypatch.setattr(db, "get_outcomes", boom)
    asyncio.run(eng.cycle())                           # must not raise
    assert "learning refresh failed" in caplog.text


def test_signal_persistence_runs_off_the_event_loop(db, monkeypatch):
    """An approved signal is written with ``asyncio.to_thread``, not on the loop thread."""
    import orchestrator.engine as eng_mod
    eng = _wired_engine(db, fresh=True)
    approve = {"approved": True, "status": "APPROVED", "failures": [], "warnings": []}
    monkeypatch.setattr(eng_mod, "institutional_gates", lambda **k: dict(approve))
    monkeypatch.setattr(eng_mod, "ensemble_gate", lambda *a, **k: {"approved": True, "ensembleScore": 99})
    monkeypatch.setattr(eng_mod, "evaluate_gold_desk",
                        lambda *a, **k: {"applies": False, "softBlock": False, "hardBlock": False})
    threads = []
    monkeypatch.setattr(db, "save_signal", lambda doc: threads.append(threading.current_thread()))

    async def go():
        main = threading.current_thread()
        out = await eng._analyze_symbol("EURUSD", [])
        return main, out

    main, out = asyncio.run(go())
    assert out["action"] in ("LONG", "SHORT"), out["blockedReasons"]
    assert threads and threads[0] is not main
