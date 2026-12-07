"""A loss streak is a cool-off, not a life sentence.

The gate blocks a symbol on 3 losses. A blocked symbol emits no signals, so it
records no win to end the streak: unbounded, the third loss locked the symbol
out forever (outcomes persist across restarts)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from config import Settings
from engines.pipeline import institutional_gates
from orchestrator.engine import Orchestrator, consecutive_losses
from services.bus import EventBus

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


def row(outcome, hours_ago, symbol="EURUSD", naive=False):
    closed = NOW - timedelta(hours=hours_ago)
    return {"symbol": symbol, "outcome": outcome, "closedAt": closed.replace(tzinfo=None) if naive else closed}


def streak(rows, cooldown_hours=24):
    return consecutive_losses(rows, "EURUSD", since=NOW - timedelta(hours=cooldown_hours))


def test_without_a_window_nothing_changes():
    assert consecutive_losses([row("LOSS", 900), row("LOSS", 901)], "EURUSD") == 2


def test_only_losses_inside_the_window_count():
    rows = [row("LOSS", 1), row("LOSS", 5), row("LOSS", 30)]       # newest first
    assert streak(rows, 24) == 2
    assert streak(rows, 2) == 1
    assert streak(rows, 0.5) == 0


def test_a_win_inside_the_window_still_ends_the_streak():
    assert streak([row("LOSS", 1), row("WIN", 2), row("LOSS", 3)]) == 1


def test_a_win_outside_the_window_is_irrelevant():
    assert streak([row("LOSS", 1), row("WIN", 40), row("LOSS", 41)]) == 1


def test_naive_mongo_datetimes_are_treated_as_utc():
    assert streak([row("LOSS", 1, naive=True), row("LOSS", 2, naive=True), row("LOSS", 3, naive=True)]) == 3
    assert streak([row("LOSS", 30, naive=True)]) == 0


def test_an_outcome_with_no_close_time_cannot_lock_a_symbol():
    undated = [{"symbol": "EURUSD", "outcome": "LOSS"}] * 5 + [{"symbol": "EURUSD", "outcome": "LOSS", "closedAt": "yesterday"}]
    assert streak(undated) == 0


def test_the_lockout_ends_by_itself():
    losses = [row("LOSS", 1), row("LOSS", 2), row("LOSS", 3)]

    def gate(hours_later):
        now = NOW + timedelta(hours=hours_later)
        n = consecutive_losses(losses, "EURUSD", since=now - timedelta(hours=24))
        return institutional_gates(
            score=80, rr=2.0, regime={"structure": "DIRECTIONAL", "tradeability": 70},
            risk_approved=True, effective_risk=0.5, consensus=0.8,
            ensemble={"approved": True, "ensembleScore": 70}, learning_action=None,
            symbol_loss_streak=n, core_directions={"smc": "LONG"}, signal_direction="LONG")

    assert not gate(0)["approved"]                      # blocked right after the third loss
    assert not gate(20)["approved"]                     # still inside the cool-off
    assert gate(23.5)["approved"]                       # oldest loss (3h) has aged out: only 2 left
    assert gate(48)["approved"]                         # long past


def test_the_engine_uses_the_configured_cooldown():
    eng = Orchestrator(Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", SYMBOL_LOSS_COOLDOWN_HOURS=2),
                       EventBus(), None, None, None, None, None)
    now = datetime.now(UTC)
    eng._outcomes = [{"symbol": "EURUSD", "outcome": "LOSS", "closedAt": now - timedelta(hours=1)},
                     {"symbol": "EURUSD", "outcome": "LOSS", "closedAt": now - timedelta(hours=3)}]
    assert eng._symbol_loss_streak("EURUSD") == 1
    assert eng._symbol_loss_streak("GBPUSD") == 0


def test_cooldown_setting_default_and_bounds():
    assert Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15").SYMBOL_LOSS_COOLDOWN_HOURS == 24.0
    for bad in (0, -1, 169):
        with pytest.raises(ValidationError):
            Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", SYMBOL_LOSS_COOLDOWN_HOURS=bad)
