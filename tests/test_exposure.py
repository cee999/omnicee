"""Exposure limits across live signals: correlation, max-open and per-class risk.

``CorrelationFilter`` was built but never called, and could not have worked if it
had been: it keyed positions by signal id yet looked them up by symbol, and
passed the id (not the symbol) to the correlation lookup, so every correlation
came back 0. It is now stateless and the engine feeds it the live signals.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest
from pydantic import ValidationError

import orchestrator.engine as eng_mod
from config import Settings
from engines.pipeline import institutional_gates
from orchestrator.lifecycle import ActiveSignal, SignalLifecycle, active_from_doc
from risk.stack import CorrelationFilter
from tests.test_learning_loop import _wired_engine
from tests.test_signal_lifecycle_engine import Recorder

HOUR = 3_600_000
T0 = 1_800_000_000_000


# ------------------------------------------------------------------ correlation table
@pytest.mark.parametrize("a,b,expected", [
    ("EURUSD", "GBPUSD", 0.85), ("gbpusd", "EURUSD", 0.85),
    ("EURUSD", "USDCHF", -0.90), ("BTCUSDT", "ETHUSDT", 0.90), ("EURUSD", "UUP", -0.97),
    ("EURUSD", "AUDUSD", 0.75), ("GBPUSD", "AUDUSD", 0.75),   # same group, no explicit pair
    ("XAUUSD", "XAGUSD", 0.75), ("USDJPY", "USDCHF", 0.75),
    ("BTCUSDT", "EURUSD", 0.0), ("XAUUSD", "USOIL", 0.0),
])
def test_correlation_comes_from_the_table_then_the_groups(a, b, expected):
    assert CorrelationFilter.correlation(a, b) == expected
    assert CorrelationFilter.correlation(b, a) == expected


# ------------------------------------------------------------------------- the rules
def pos(symbol, direction, risk=0.5):
    return (symbol, direction, risk)


def test_nothing_open_means_room():
    out = CorrelationFilter().check("EURUSD", "LONG", 0.5, [])
    assert out == {"allowed": True, "reason": None, "conflicts": []}


@pytest.mark.parametrize("n,allowed", [(4, True), (5, False), (6, False)])
def test_max_open_signals(n, allowed):
    others = [pos(f"SYM{i}USDT", "LONG", 0.1) for i in range(n)]      # uncorrelated, small risk
    out = CorrelationFilter().check("EURUSD", "LONG", 0.5, others)
    assert out["allowed"] is allowed
    if not allowed:
        assert out["reason"] == "max open signals (5)"


def test_two_correlated_signals_exposed_the_same_way_block_a_third():
    out = CorrelationFilter().check("EURUSD", "LONG", 0.5, [pos("GBPUSD", "LONG"), pos("AUDUSD", "LONG")])
    assert out["allowed"] is False and out["reason"] == "2 compounding correlated signals"
    assert [c["symbol"] for c in out["conflicts"]] == ["GBPUSD", "AUDUSD"]
    assert all(c["type"] == "COMPOUNDING" for c in out["conflicts"])


def test_one_correlated_signal_is_still_allowed_but_reported():
    out = CorrelationFilter().check("EURUSD", "LONG", 0.5, [pos("GBPUSD", "LONG")])
    assert out["allowed"] is True
    assert [(c["symbol"], c["corr"]) for c in out["conflicts"]] == [("GBPUSD", 0.85)]


def test_opposite_direction_on_positively_correlated_pairs_is_a_hedge_not_a_pile_on():
    out = CorrelationFilter().check("EURUSD", "LONG", 0.5, [pos("GBPUSD", "SHORT"), pos("AUDUSD", "SHORT")])
    assert out["allowed"] is True and out["conflicts"] == []


def test_negative_correlation_compounds_when_the_directions_differ():
    # Long USDCHF and long UUP are both short-EURUSD in effect: a new short EURUSD piles on.
    others = [pos("USDCHF", "LONG"), pos("UUP", "LONG")]
    assert CorrelationFilter().check("EURUSD", "SHORT", 0.5, others)["allowed"] is False
    assert CorrelationFilter().check("EURUSD", "LONG", 0.5, others)["allowed"] is True


def test_uncorrelated_symbols_are_ignored():
    others = [pos("BTCUSDT", "LONG", 0.5), pos("XAUUSD", "LONG", 0.5)]
    assert CorrelationFilter().check("EURUSD", "LONG", 0.5, others)["conflicts"] == []


def test_the_limits_are_configurable():
    others = [pos("GBPUSD", "LONG")]
    assert CorrelationFilter(max_correlated=1).check("EURUSD", "LONG", 0.5, others)["allowed"] is False
    assert CorrelationFilter(max_open=1).check("EURUSD", "LONG", 0.5, [pos("BTCUSDT", "LONG")])["allowed"] is False
    assert CorrelationFilter(threshold=0.9).check(
        "EURUSD", "LONG", 0.5, [pos("GBPUSD", "LONG"), pos("AUDUSD", "LONG")])["allowed"] is True


def test_symbols_are_case_insensitive_and_any_iterable_works():
    gen = (p for p in [("gbpusd", "LONG", 0.5), ("audusd", "LONG", 0.5)])
    assert CorrelationFilter().check("eurusd", "LONG", 0.5, gen)["allowed"] is False


# --------------------------------------------------------------- per-class risk caps
def test_class_exposure_is_blocked_above_the_cap():
    # FOREX_MAJOR cap is 6%. Opposite directions so correlation is not what blocks.
    others = [pos("GBPUSD", "SHORT", 3.0), pos("AUDUSD", "SHORT", 2.5)]
    out = CorrelationFilter().check("EURUSD", "LONG", 1.0, others)
    assert out["allowed"] is False and out["reason"] == "FOREX_MAJOR exposure 6.5% > 6%"


def test_class_exposure_exactly_at_the_cap_is_allowed():
    others = [pos("GBPUSD", "SHORT", 3.0), pos("AUDUSD", "SHORT", 2.0)]
    assert CorrelationFilter().check("EURUSD", "LONG", 1.0, others)["allowed"] is True


def test_risk_in_other_classes_does_not_count():
    # 5.5 + 1.0 = 6.5 would exceed the FOREX cap of 6 if classes were pooled.
    assert CorrelationFilter().check("EURUSD", "LONG", 1.0, [pos("BTCUSDT", "LONG", 5.5)])["allowed"] is True


@pytest.mark.parametrize("symbol,expected", [
    ("BTCUSDT", "CRYPTO"), ("ETHUSDT", "CRYPTO"), ("SOLUSDT", "CRYPTO"), ("BTCUSDC", "CRYPTO"),
    ("USDCHF", "FOREX_CROSS"), ("USDTRY", "FOREX_CROSS"), ("USDJPY", "FOREX_CROSS"),
    ("EURUSD", "FOREX_MAJOR"), ("GBPUSD", "FOREX_MAJOR"), ("XAUUSD", "METALS"), ("XAGUSD", "METALS"),
    ("USOIL", "ENERGY"), ("UUP", "INDICES"),
])
def test_asset_class_uses_the_symbol_not_a_substring(symbol, expected):
    from risk.stack import asset_class
    assert asset_class(symbol) == expected


@pytest.mark.parametrize("symbol", ["BTCUSDT", "ETHUSDT", "XAUUSD", "XAGUSD", "USOIL", "EURUSD",
                                    "GBPUSD", "USDJPY", "USDCHF", "UUP", "SPY", "XYZ123"])
def test_every_asset_class_has_an_exposure_cap(symbol):
    from risk.stack import MAX_CLASS_EXPOSURE_PCT, asset_class
    assert asset_class(symbol) in MAX_CLASS_EXPOSURE_PCT


@pytest.mark.parametrize("symbol,cap", [("USDJPY", 4), ("UUP", 4), ("USOIL", 2), ("BTCUSDT", 5), ("XAUUSD", 4)])
def test_each_class_is_held_to_its_own_cap(symbol, cap):
    held = {"USDJPY": "USDCHF", "UUP": "SPY", "USOIL": "CL=F", "BTCUSDT": "SOLUSDT", "XAUUSD": "XAGUSD"}[symbol]
    from risk.stack import asset_class
    assert asset_class(held) == asset_class(symbol)
    just_under = CorrelationFilter(max_correlated=9).check(symbol, "LONG", 0.5, [pos(held, "SHORT", cap - 0.5)])
    just_over = CorrelationFilter(max_correlated=9).check(symbol, "LONG", 0.6, [pos(held, "SHORT", cap - 0.5)])
    assert just_under["allowed"] is True and just_over["allowed"] is False


@pytest.mark.parametrize("symbol,other,risk_other,cap_name", [
    ("XAGUSD", "XAUUSD", 3.5, "METALS"),
    ("ETHUSDT", "BTCUSDT", 4.5, "CRYPTO"),
])
def test_other_classes_use_their_own_caps(symbol, other, risk_other, cap_name):
    out = CorrelationFilter().check(symbol, "LONG", 1.0, [pos(other, "LONG", risk_other)])
    assert out["allowed"] is False and cap_name in out["reason"]


# ------------------------------------------------------------------ the gate message
def _gates(**over):
    kw = dict(score=80, rr=2.0, regime={"structure": "DIRECTIONAL", "tradeability": 70},
              risk_approved=True, effective_risk=0.5, consensus=0.8,
              ensemble={"approved": True, "ensembleScore": 70}, learning_action=None,
              symbol_loss_streak=0, core_directions={}, signal_direction="LONG")
    kw.update(over)
    return institutional_gates(**kw)


def test_the_specific_risk_reason_is_the_gate_failure():
    g = _gates(risk_approved=False, risk_failure="exposure: max open signals (5)")
    assert g["failures"] == ["exposure: max open signals (5)"] and not g["approved"]


def test_the_generic_message_remains_when_no_reason_is_given():
    assert _gates(risk_approved=False)["failures"] == ["risk evaluation rejected"]


def test_a_reason_is_ignored_when_risk_is_approved():
    assert _gates(risk_failure="stale")["approved"] is True


# ------------------------------------------------------ lifecycle: exposure + risk pct
def live(symbol, direction="LONG", risk=0.5, **kw):
    return ActiveSignal(f"id-{symbol}", symbol, direction, kw.get("stop", 1.0), kw.get("target"), T0, risk)


def test_open_signals_are_those_on_other_symbols():
    lc = SignalLifecycle(24 * HOUR)
    for s in (live("EURUSD"), live("GBPUSD"), live("XAUUSD")):
        lc.register(s)
    assert sorted(s.symbol for s in lc.open_signals(excluding="EURUSD")) == ["GBPUSD", "XAUUSD"]
    assert lc.open_signals(excluding="BTCUSDT") != []
    assert SignalLifecycle(HOUR).open_signals(excluding="EURUSD") == []


def test_live_signal_drops_an_ended_one_and_keeps_a_live_one():
    lc = SignalLifecycle(24 * HOUR)
    lc.register(live("EURUSD", "LONG", stop=99.0))
    args = dict(now_ms=T0 + HOUR, bars=[], recorded_ids=set())
    assert lc.live_signal("EURUSD", price=100.0, **args).symbol == "EURUSD"
    assert lc.live_signal("EURUSD", price=98.0, **args) is None
    assert lc.active("EURUSD") is None


@pytest.mark.parametrize("raw,expected", [(0.5, 0.5), (2, 2.0), (0, None), (-1.0, None), (None, None),
                                          ("0.5", None), (float("nan"), None), (True, None)])
def test_risk_pct_is_restored_only_when_it_is_a_positive_number(raw, expected):
    doc = {"id": "s", "symbol": "EURUSD", "action": "LONG", "timestamp": T0,
           "stopLoss": {"price": 99.0}, "riskPct": raw}
    assert active_from_doc(doc).risk_pct == expected


def test_a_stored_signal_from_before_risk_was_recorded_restores_with_unknown_risk():
    doc = {"id": "s", "symbol": "EURUSD", "action": "LONG", "timestamp": T0, "stopLoss": {"price": 99.0}}
    assert active_from_doc(doc).risk_pct is None


# ------------------------------------------------------------------- engine wiring
@pytest.fixture
def gates_follow_risk(monkeypatch):
    """Every gate passes except the risk gate, which reports exactly what the engine told it."""
    def gates(**k):
        ok = k["risk_approved"]
        return {"approved": ok, "status": "APPROVED" if ok else "REJECTED",
                "failures": [] if ok else [k.get("risk_failure") or "risk evaluation rejected"],
                "warnings": []}
    monkeypatch.setattr(eng_mod, "institutional_gates", gates)
    monkeypatch.setattr(eng_mod, "ensemble_gate", lambda *a, **k: {"approved": True, "ensembleScore": 99})
    monkeypatch.setattr(eng_mod, "evaluate_gold_desk",
                        lambda *a, **k: {"applies": False, "softBlock": False, "hardBlock": False})


def engine(db=None, balance=10_000.0, **settings):
    eng = _wired_engine(db, fresh=True)
    if settings:
        eng.cfg = Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", **settings)
        eng.correlation = CorrelationFilter(max_open=eng.cfg.MAX_OPEN_SIGNALS,
                                            max_correlated=eng.cfg.MAX_CORRELATED_SIGNALS)
    if balance:
        eng.sync_balance(balance)
    return eng


def analyse(eng):
    return asyncio.run(eng._analyze_symbol("EURUSD", []))


def direction_of_the_fixture(gates_follow_risk):
    return analyse(engine())["action"]


def put_live(eng, symbol, direction, risk=0.5):
    eng.lifecycle.register(ActiveSignal(f"live-{symbol}", symbol, direction, 1e-6, None,
                                        int(time.time() * 1000), risk))


def test_with_room_the_signal_goes_out_and_records_its_risk(gates_follow_risk, db):
    eng = engine(db)
    out = Recorder(eng)
    sig = analyse(eng)
    assert sig["action"] in ("LONG", "SHORT") and sig["riskPct"] and sig["riskPct"] > 0
    assert eng.lifecycle.active("EURUSD").risk_pct == sig["riskPct"]
    assert db.get_signals()[0]["riskPct"] == sig["riskPct"] and len(out.signals) == 1


def test_the_filter_is_asked_about_this_signals_symbol_direction_and_risk(gates_follow_risk, monkeypatch):
    eng = engine()
    put_live(eng, "GBPUSD", "SHORT", 1.5)
    seen = []

    def spy(*args):
        seen.append(args)
        return {"allowed": True, "reason": None, "conflicts": []}

    monkeypatch.setattr(eng.correlation, "check", spy)
    sig = analyse(eng)
    symbol, direction, risk, exposure = seen[0]
    assert (symbol, direction, risk) == ("EURUSD", sig["action"], sig["riskPct"])
    assert exposure == [("GBPUSD", "SHORT", 1.5)]


def test_five_live_signals_elsewhere_hold_a_new_one_back(gates_follow_risk, db):
    eng = engine(db)
    out = Recorder(eng)
    for sym in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT"):
        put_live(eng, sym, "LONG", 0.1)
    sig = analyse(eng)
    assert sig["action"] == "WAIT" and "exposure: max open signals (5)" in sig["blockedReasons"]
    assert out.signals == [] and db.get_signals() == []
    assert eng.lifecycle.active("EURUSD") is None


def test_four_live_signals_elsewhere_leave_room(gates_follow_risk):
    eng = engine()
    for sym in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"):
        put_live(eng, sym, "LONG", 0.1)
    assert analyse(eng)["action"] in ("LONG", "SHORT")


def test_the_open_limit_is_configurable(gates_follow_risk):
    eng = engine(MAX_OPEN_SIGNALS=2)
    put_live(eng, "AAAUSDT", "LONG", 0.1)
    put_live(eng, "BBBUSDT", "LONG", 0.1)
    assert analyse(eng)["action"] == "WAIT"


def test_two_correlated_signals_the_same_way_hold_a_third_back(gates_follow_risk):
    side = direction_of_the_fixture(gates_follow_risk)
    eng = engine()
    put_live(eng, "GBPUSD", side)
    put_live(eng, "AUDUSD", side)
    sig = analyse(eng)
    assert sig["action"] == "WAIT" and "exposure: 2 compounding correlated signals" in sig["blockedReasons"]


def test_one_correlated_signal_or_a_hedge_does_not(gates_follow_risk):
    side = direction_of_the_fixture(gates_follow_risk)
    other = "SHORT" if side == "LONG" else "LONG"
    one = engine()
    put_live(one, "GBPUSD", side)
    assert analyse(one)["action"] == side
    hedge = engine()
    put_live(hedge, "GBPUSD", other)
    put_live(hedge, "AUDUSD", other)
    assert analyse(hedge)["action"] == side


def test_class_risk_across_live_signals_is_capped(gates_follow_risk):
    side = direction_of_the_fixture(gates_follow_risk)
    other = "SHORT" if side == "LONG" else "LONG"
    eng = engine()
    put_live(eng, "GBPUSD", other, 3.0)
    put_live(eng, "AUDUSD", other, 3.0)
    sig = analyse(eng)
    assert sig["action"] == "WAIT" and any("FOREX_MAJOR exposure" in r for r in sig["blockedReasons"])


def test_a_signal_with_unknown_risk_counts_at_the_configured_risk(gates_follow_risk):
    eng = engine(RISK_PCT_PER_TRADE=2.0)
    eng.lifecycle.register(replace(live("GBPUSD", "SHORT"), risk_pct=None, emitted_ms=int(time.time() * 1000)))
    assert eng._open_exposure("EURUSD") == [("GBPUSD", "SHORT", 2.0)]


def test_a_symbols_own_live_signal_does_not_count_against_it(gates_follow_risk, db):
    """Its repeat must stay a repeat, not turn into a WAIT because it 'already has' a position."""
    side = direction_of_the_fixture(gates_follow_risk)
    eng = engine(db)
    first = analyse(eng)
    for sym in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"):
        put_live(eng, sym, "LONG", 0.1)           # 4 others + its own = 5, but its own is excluded
    again = analyse(eng)
    assert again["action"] == side and again["duplicateOf"] == first["id"]


def test_a_live_signal_that_price_has_ended_stops_counting_even_without_a_new_signal(gates_follow_risk):
    eng = engine(balance=0)                       # the sizer refuses: this analysis cannot emit a replacement
    close = eng.fm.store.get("EURUSD", "M15")[-1]["close"]
    eng.lifecycle.register(ActiveSignal("old", "EURUSD", "LONG", close + 1.0, None,
                                        int(time.time() * 1000), 0.5))       # stop above price: hit
    assert analyse(eng)["action"] == "WAIT"
    assert eng.lifecycle.active("EURUSD") is None


def test_a_live_signal_that_price_has_not_ended_keeps_counting(gates_follow_risk):
    eng = engine(balance=0)
    close = eng.fm.store.get("EURUSD", "M15")[-1]["close"]
    eng.lifecycle.register(ActiveSignal("keep", "EURUSD", "LONG", close - 50.0, close + 50.0,
                                        int(time.time() * 1000), 0.5))
    assert analyse(eng)["action"] == "WAIT"
    assert eng.lifecycle.active("EURUSD").signal_id == "keep"


def test_a_sizer_rejection_reports_its_own_reason(gates_follow_risk):
    eng = engine(balance=0)                       # unknown balance: the sizer refuses
    sig = analyse(eng)
    assert sig["action"] == "WAIT"
    assert any("balance unknown" in r for r in sig["blockedReasons"])


def test_exposure_is_not_evaluated_when_the_sizer_already_refused(gates_follow_risk, monkeypatch):
    eng = engine(balance=0)
    called = []
    monkeypatch.setattr(eng.correlation, "check", lambda *a, **k: called.append(1) or {"allowed": True})
    analyse(eng)
    assert called == []


def test_a_restarted_engine_still_counts_the_signals_that_are_live(gates_follow_risk, db):
    for sym in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT"):
        db.save_signal({"id": f"s-{sym}", "symbol": sym, "action": "LONG", "timestamp": int(time.time() * 1000),
                        "stopLoss": {"price": 1e-6}, "riskPct": 0.1})
    eng = engine(db)
    asyncio.run(eng._seed_lifecycle())
    assert analyse(eng)["action"] == "WAIT"


# ------------------------------------------------------------------------ settings
def test_the_engine_builds_the_filter_from_settings():
    eng = _wired_engine(None)
    assert (eng.correlation.max_open, eng.correlation.max_correlated) == (5, 2)
    from orchestrator.engine import Orchestrator
    from services.bus import EventBus
    custom = Orchestrator(Settings(SYMBOLS="EURUSD", TIMEFRAMES="M15", MAX_OPEN_SIGNALS=3,
                                   MAX_CORRELATED_SIGNALS=1), EventBus(), None, None, None, None, None)
    assert (custom.correlation.max_open, custom.correlation.max_correlated) == (3, 1)


@pytest.mark.parametrize("name,bad", [("MAX_OPEN_SIGNALS", 0), ("MAX_OPEN_SIGNALS", 51),
                                      ("MAX_CORRELATED_SIGNALS", 0), ("MAX_CORRELATED_SIGNALS", 11)])
def test_the_limits_are_bounded(name, bad):
    with pytest.raises(ValidationError):
        Settings(**{name: bad})
