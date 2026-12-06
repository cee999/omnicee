"""The engine announces a standing setup once, and survives a restart doing so."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest

import orchestrator.engine as eng_mod
from orchestrator.lifecycle import ActiveSignal
from tests.test_learning_loop import _wired_engine

ACTIONABLE = ("LONG", "SHORT")
HOUR = 3_600_000


@pytest.fixture
def approve_everything(monkeypatch):
    """Let a directional pipeline signal through every downstream gate."""
    monkeypatch.setattr(eng_mod, "institutional_gates",
                        lambda **k: {"approved": True, "status": "APPROVED", "failures": [], "warnings": []})
    monkeypatch.setattr(eng_mod, "ensemble_gate", lambda *a, **k: {"approved": True, "ensembleScore": 99})
    monkeypatch.setattr(eng_mod, "evaluate_gold_desk",
                        lambda *a, **k: {"applies": False, "softBlock": False, "hardBlock": False})


class Recorder:
    """Counts what actually leaves the engine."""

    def __init__(self, eng):
        self.signals: list[dict] = []
        self.pushes = 0
        real_emit = eng.bus.emit

        async def emit(event, payload=None, *a, **k):
            if event == "signal":
                self.signals.append(payload)
            return await real_emit(event, payload, *a, **k)

        async def dispatch(sig):
            self.pushes += 1

        eng.bus.emit = emit
        eng.alerts.dispatch_signal = dispatch


def engine(db, **kw):
    eng = _wired_engine(db, fresh=True, **kw)
    return eng, Recorder(eng)


def analyse(eng):
    return asyncio.run(eng._analyze_symbol("EURUSD", []))


def kinds(eng):
    return [r["kind"] for r in eng.audit.tail(50)]


# ------------------------------------------------------------------ the core rule
def test_a_standing_setup_is_announced_once(db, approve_everything):
    eng, out = engine(db)
    first, second, third = analyse(eng), analyse(eng), analyse(eng)
    assert first["action"] in ACTIONABLE and "duplicateOf" not in first
    assert second["duplicateOf"] == third["duplicateOf"] == first["id"]
    assert len(out.signals) == 1 and out.pushes == 1
    assert len(db.get_signals()) == 1
    assert kinds(eng).count("signal") == 1 and kinds(eng).count("signal_repeat") == 2


def test_a_repeat_still_reports_the_current_action_and_updates_the_ranker(db, approve_everything):
    eng, _ = engine(db)
    first = analyse(eng)
    again = analyse(eng)
    assert again["action"] == first["action"]
    assert eng.ranker is not None


def test_signal_state_is_not_registered_for_a_wait(db, monkeypatch):
    eng, out = engine(db)         # gates not approved: the engine WAITs
    result = analyse(eng)
    assert result["action"] == "WAIT" and out.signals == []
    assert eng.lifecycle.active("EURUSD") is None


# ------------------------------------------------------ each way a signal can end
def _live(eng):
    return eng.lifecycle.active("EURUSD")


def _last_close(eng):
    return eng.fm.store.get("EURUSD", "M15")[-1]["close"]


def test_price_reaching_the_stop_lets_the_next_signal_through(db, approve_everything):
    eng, out = engine(db)
    first = analyse(eng)
    live = _live(eng)
    close = _last_close(eng)
    # Move the stop to the far side of the current price: it has been reached.
    eng.lifecycle.register(replace(live, stop=close + 1 if live.direction == "LONG" else close - 1))
    second = analyse(eng)
    assert "duplicateOf" not in second and second["id"] != first["id"]
    assert len(out.signals) == 2


def test_price_reaching_the_target_lets_the_next_signal_through(db, approve_everything):
    eng, out = engine(db)
    analyse(eng)
    live = _live(eng)
    close = _last_close(eng)
    eng.lifecycle.register(replace(live, target=close - 1 if live.direction == "LONG" else close + 1))
    assert "duplicateOf" not in analyse(eng)
    assert len(out.signals) == 2


def test_a_recorded_outcome_lets_the_next_signal_through(db, approve_everything):
    eng, out = engine(db)
    first = analyse(eng)
    eng._outcomes = [{"signalId": first["id"], "outcome": "WIN"}]
    assert "duplicateOf" not in analyse(eng)
    assert len(out.signals) == 2


def test_an_outcome_for_a_different_signal_does_not(db, approve_everything):
    eng, out = engine(db)
    analyse(eng)
    eng._outcomes = [{"signalId": "someone-else", "outcome": "WIN"}]
    assert "duplicateOf" in analyse(eng)
    assert len(out.signals) == 1


def test_the_backstop_age_lets_the_next_signal_through(db, approve_everything):
    eng, out = engine(db)
    analyse(eng)
    live = _live(eng)
    eng.lifecycle.register(replace(live, emitted_ms=int(time.time() * 1000) - 25 * HOUR))
    assert "duplicateOf" not in analyse(eng)
    assert len(out.signals) == 2


def test_an_opposite_signal_replaces_the_live_one(db, approve_everything):
    eng, out = engine(db)
    first = analyse(eng)
    live = _live(eng)
    opposite = "SHORT" if live.direction == "LONG" else "LONG"
    # Pretend the earlier signal was the other way round: today's one is a flip.
    eng.lifecycle.register(ActiveSignal("old", "EURUSD", opposite,
                                        stop=live.stop, target=live.target,
                                        emitted_ms=int(time.time() * 1000)))
    flipped = analyse(eng)
    assert "duplicateOf" not in flipped and flipped["action"] == first["action"]
    assert _live(eng).signal_id == flipped["id"] and _live(eng).direction == first["action"]
    assert len(out.signals) == 2


def test_a_signal_is_tracked_with_its_own_levels(db, approve_everything):
    eng, _ = engine(db)
    sig = analyse(eng)
    live = _live(eng)
    assert live.signal_id == sig["id"] and live.direction == sig["action"]
    assert live.stop == sig["stopLoss"]["price"]
    assert live.target == sig["targets"][0]["price"]
    assert live.emitted_ms == sig["timestamp"]


# ----------------------------------------------------------------- cycle statistics
def test_cycle_stats_separate_new_signals_from_repeats(db, approve_everything, monkeypatch):
    async def no_news(limit=30):
        return []

    monkeypatch.setattr(eng_mod, "fetch_news", no_news)
    eng, _ = engine(db)
    eng.fm.resolved_market_rows = lambda: [{"symbol": "EURUSD", "price": _last_close(eng)}]
    asyncio.run(eng.cycle())
    assert (eng._last_cycle_stats["signaled"], eng._last_cycle_stats["repeated"]) == (1, 0)
    asyncio.run(eng.cycle())
    assert (eng._last_cycle_stats["signaled"], eng._last_cycle_stats["repeated"]) == (0, 1)
    assert eng._last_cycle_stats["errors"] == 0


# ------------------------------------------------------------------------ restarts
def test_a_restart_does_not_re_announce_a_live_signal(db, approve_everything):
    first_engine, _ = engine(db)
    original = analyse(first_engine)
    assert len(db.get_signals()) == 1

    restarted, out = engine(db)                       # new process, same database
    assert restarted.lifecycle.active("EURUSD") is None
    asyncio.run(restarted._seed_lifecycle())
    assert restarted.lifecycle.active("EURUSD").signal_id == original["id"]
    again = analyse(restarted)
    assert again["duplicateOf"] == original["id"]
    assert out.signals == [] and len(db.get_signals()) == 1


def test_without_restoring_state_a_restart_would_announce_again(db, approve_everything):
    """The control for the test above: this is what restoring prevents."""
    analyse(engine(db)[0])
    restarted, out = engine(db)
    analyse(restarted)
    assert len(out.signals) == 1 and len(db.get_signals()) == 2


def test_restoring_waits_for_the_store_to_answer(db, monkeypatch):
    eng, _ = engine(db)
    real = db.get_signals_checked
    answers = iter([(False, [])])                     # first call: store unreachable
    monkeypatch.setattr(db, "get_signals_checked",
                        lambda *a, **k: next(answers, None) or real(*a, **k))
    asyncio.run(eng._seed_lifecycle())
    assert eng._lifecycle_seeded is False
    asyncio.run(eng._seed_lifecycle())
    assert eng._lifecycle_seeded is True


def test_restoring_happens_once(db, monkeypatch):
    eng, _ = engine(db)
    calls = []
    real = db.get_signals_checked
    monkeypatch.setattr(db, "get_signals_checked", lambda *a, **k: calls.append(1) or real(*a, **k))
    asyncio.run(eng._seed_lifecycle())
    asyncio.run(eng._seed_lifecycle())
    assert len(calls) == 1


def test_signals_older_than_the_backstop_are_not_restored(db):
    stale = int(time.time() * 1000) - 25 * HOUR
    db.save_signal({"id": "stale", "symbol": "EURUSD", "action": "LONG", "timestamp": stale,
                    "stopLoss": {"price": 1.0}, "targets": [{"price": 2.0}]})
    eng, _ = engine(db)
    asyncio.run(eng._seed_lifecycle())
    assert eng.lifecycle.active("EURUSD") is None and eng._lifecycle_seeded is True


def test_a_stored_signal_without_a_stop_is_not_restored(db):
    db.save_signal({"id": "nostop", "symbol": "EURUSD", "action": "LONG",
                    "timestamp": int(time.time() * 1000), "stopLoss": None})
    eng, _ = engine(db)
    asyncio.run(eng._seed_lifecycle())
    assert eng.lifecycle.active("EURUSD") is None


def test_a_failing_restore_does_not_stop_the_cycle_or_the_learning_refresh(db, monkeypatch, caplog):
    eng, _ = engine(db)
    eng.fm.resolved_market_rows = lambda: []
    monkeypatch.setattr(db, "get_signals_checked", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    refreshed = []
    real = eng._refresh_learning

    async def spy():
        refreshed.append(1)
        await real()

    monkeypatch.setattr(eng, "_refresh_learning", spy)
    asyncio.run(eng.cycle())
    assert "signal lifecycle restore failed" in caplog.text and refreshed == [1]
