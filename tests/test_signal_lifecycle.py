"""A setup that keeps passing every gate is announced once.

The engine re-analyses every cycle (45 s) and had no memory of what it had
already sent, so a standing setup was emitted, saved and pushed again each time.
A signal now stays live until its own stop/target is reached, an outcome is
recorded for it, an opposite signal replaces it, or a backstop age passes.
"""

from __future__ import annotations

import asyncio
import math

import pytest
from pydantic import ValidationError

from config import Settings
from orchestrator.lifecycle import ActiveSignal, SignalLifecycle, active_from_doc

HOUR = 3_600_000
T0 = 1_800_000_000_000  # emission time (ms)


def sig(direction="LONG", stop=99.0, target=102.0, symbol="EURUSD", signal_id="s1", emitted=T0):
    return ActiveSignal(signal_id, symbol, direction, stop, target, emitted)


def lifecycle(*signals, max_age_ms=24 * HOUR):
    lc = SignalLifecycle(max_age_ms)
    for s in signals:
        lc.register(s)
    return lc


def ask(lc, direction="LONG", *, symbol="EURUSD", now=T0 + HOUR, price=100.0, bars=(), recorded=()):
    return lc.repeat_of(symbol, direction, now_ms=now, price=price, bars=bars,
                        recorded_ids=set(recorded))


# ------------------------------------------------------------- the basic rule
def test_nothing_live_means_nothing_to_repeat():
    assert ask(lifecycle()) is None


def test_the_same_direction_while_live_is_a_repeat():
    live = sig()
    assert ask(lifecycle(live)) == live


def test_the_opposite_direction_is_a_new_signal_and_replaces_the_live_one():
    lc = lifecycle(sig("LONG"))
    assert ask(lc, "SHORT") is None
    lc.register(sig("SHORT", stop=101.0, target=98.0, signal_id="s2"))
    assert ask(lc, "SHORT").signal_id == "s2"
    assert ask(lc, "LONG") is None            # the earlier long is superseded


def test_symbols_are_independent():
    lc = lifecycle(sig(symbol="EURUSD"))
    assert ask(lc, symbol="XAUUSD") is None
    assert ask(lc, symbol="EURUSD") is not None


# ------------------------------------------------------- price ends the signal
@pytest.mark.parametrize("price", [99.0, 98.5])
def test_long_ends_when_price_reaches_the_stop(price):
    lc = lifecycle(sig("LONG", stop=99.0))
    assert ask(lc, price=price) is None and lc.active("EURUSD") is None


@pytest.mark.parametrize("price", [102.0, 103.0])
def test_long_ends_when_price_reaches_the_target(price):
    assert ask(lifecycle(sig("LONG", target=102.0)), price=price) is None


@pytest.mark.parametrize("price,still_live", [(101.0, False), (101.5, False), (100.0, True)])
def test_short_ends_when_price_reaches_its_stop(price, still_live):
    got = ask(lifecycle(sig("SHORT", stop=101.0, target=98.0)), "SHORT", price=price)
    assert (got is not None) is still_live


def test_short_target_ends_it():
    assert ask(lifecycle(sig("SHORT", stop=101.0, target=98.0)), "SHORT", price=97.9) is None


def test_price_between_stop_and_target_keeps_it_live():
    assert ask(lifecycle(sig("LONG", stop=99.0, target=102.0)), price=100.5) is not None
    assert ask(lifecycle(sig("SHORT", stop=101.0, target=98.0)), "SHORT", price=100.5) is not None


def test_a_bar_after_emission_that_touched_the_stop_ends_it_even_if_price_recovered():
    bars = [(T0 + 1, 100.5, 98.9)]                       # opened after emission, low through 99
    assert ask(lifecycle(sig("LONG", stop=99.0)), price=100.2, bars=bars) is None


def test_a_bar_after_emission_that_touched_the_target_ends_it():
    bars = [(T0 + 1, 102.2, 100.0)]
    assert ask(lifecycle(sig("LONG", target=102.0)), price=100.4, bars=bars) is None


def test_extremes_from_bars_opened_before_the_signal_are_ignored():
    bars = [(T0 - 900_000, 105.0, 90.0), (T0, 104.0, 91.0)]   # opened at/before emission
    assert ask(lifecycle(sig("LONG", stop=99.0, target=102.0)), price=100.0, bars=bars) is not None


def test_without_a_target_only_the_stop_ends_it():
    lc = lifecycle(sig("LONG", stop=99.0, target=None))
    assert ask(lc, price=150.0) is not None
    assert ask(lc, price=98.0) is None


# ------------------------------------------------- outcome and age end the signal
def test_a_recorded_outcome_ends_it():
    lc = lifecycle(sig(signal_id="s1"))
    assert ask(lc, recorded={"other"}) is not None
    assert ask(lc, recorded={"s1"}) is None and lc.active("EURUSD") is None


def test_age_ends_it_strictly_after_the_limit():
    lc = lifecycle(sig(), max_age_ms=2 * HOUR)
    assert ask(lc, now=T0 + 2 * HOUR) is not None        # exactly at the limit: still live
    assert ask(lc, now=T0 + 2 * HOUR + 1) is None


def test_an_ended_signal_no_longer_suppresses_a_new_one():
    lc = lifecycle(sig("LONG", stop=99.0))
    assert ask(lc, price=98.0) is None                   # stopped out
    assert ask(lc, price=100.0) is None                  # nothing live any more


# ------------------------------------------------------------ registration rules
@pytest.mark.parametrize("given,stored", [("BUY", "LONG"), ("sell", "SHORT"), ("LONG", "LONG")])
def test_direction_is_normalised_on_registration(given, stored):
    lc = lifecycle(sig(given))
    assert lc.active("EURUSD").direction == stored


def test_an_unknown_direction_is_refused_not_guessed():
    with pytest.raises(ValueError, match="unknown signal direction"):
        lifecycle(sig("WAIT"))


def test_a_short_registered_as_sell_uses_the_short_side_of_the_levels():
    lc = lifecycle(sig("SELL", stop=101.0, target=98.0))
    assert ask(lc, "SHORT", price=99.0) is not None      # 99 is between 98 and 101
    assert ask(lc, "SHORT", price=101.5) is None


def test_max_age_must_be_positive():
    with pytest.raises(ValueError):
        SignalLifecycle(0)


# ------------------------------------------------------------------ restore (seed)
def test_seed_keeps_the_newest_per_symbol():
    lc = SignalLifecycle(24 * HOUR)
    lc.seed([sig(signal_id="old", emitted=T0), sig(signal_id="new", emitted=T0 + 5)])
    assert lc.active("EURUSD").signal_id == "new"


def test_seed_never_replaces_a_signal_registered_since():
    lc = lifecycle(sig(signal_id="fresh", emitted=T0 + 10))
    lc.seed([sig(signal_id="stored", emitted=T0)])
    assert lc.active("EURUSD").signal_id == "fresh"


# ------------------------------------------------------- stored signal parsing
def doc(**over):
    base = {"id": "sig-1", "symbol": "EURUSD", "action": "LONG", "timestamp": T0,
            "stopLoss": {"price": 99.0}, "targets": [{"price": 102.0, "rr": 2.0}]}
    base.update(over)
    return base


def test_a_stored_signal_becomes_an_active_one():
    assert active_from_doc(doc()) == ActiveSignal("sig-1", "EURUSD", "LONG", 99.0, 102.0, T0)


@pytest.mark.parametrize("action,expected", [("BUY", "LONG"), ("SELL", "SHORT"), ("short", "SHORT")])
def test_stored_actions_are_normalised(action, expected):
    assert active_from_doc(doc(action=action)).direction == expected


@pytest.mark.parametrize("bad", [
    {"id": ""}, {"id": None}, {"symbol": ""}, {"action": "WAIT"}, {"action": None},
    {"timestamp": None}, {"timestamp": "now"}, {"timestamp": True},
    {"stopLoss": None}, {"stopLoss": {}}, {"stopLoss": {"price": None}},
    {"stopLoss": {"price": "99"}}, {"stopLoss": {"price": math.nan}},
    {"stopLoss": {"price": math.inf}}, {"stopLoss": {"price": True}},
])
def test_a_stored_signal_that_cannot_be_tracked_is_not_treated_as_live(bad):
    assert active_from_doc(doc(**bad)) is None


@pytest.mark.parametrize("targets", [None, [], [None], ["x"], [{}], [{"price": None}], [{"price": math.nan}]])
def test_a_missing_or_unusable_target_leaves_the_stop_as_the_only_end(targets):
    got = active_from_doc(doc(targets=targets))
    assert got is not None and got.target is None and got.stop == 99.0


# --------------------------------------------------------------------- setting
def test_the_backstop_defaults_to_a_day_and_converts_to_ms():
    assert Settings().SIGNAL_MAX_ACTIVE_HOURS == 24.0
    assert Settings(SIGNAL_MAX_ACTIVE_HOURS=2).SIGNAL_MAX_ACTIVE_HOURS == 2.0


@pytest.mark.parametrize("bad", [0, -1, 169])
def test_the_backstop_is_bounded(bad):
    with pytest.raises(ValidationError):
        Settings(SIGNAL_MAX_ACTIVE_HOURS=bad)


def test_the_engine_converts_hours_to_milliseconds():
    from orchestrator.engine import Orchestrator
    from services.bus import EventBus
    eng = Orchestrator(Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", SIGNAL_MAX_ACTIVE_HOURS=2),
                       EventBus(), None, None, None, None, None)
    assert eng.lifecycle.max_age_ms == 2 * HOUR
    assert asyncio.run(eng._seed_lifecycle()) is None      # no database: nothing to restore, no error
