"""The decision gates in engines/pipeline.py and the verdict explanation in the
orchestrator. These decide whether a signal goes out, so each branch is pinned."""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace

import pytest

from engines.pipeline import (
    evaluate_gold_desk,
    institutional_gates,
    intermarket_check,
    select_strategy,
)
from orchestrator.engine import wait_reasons


# ------------------------------------------------------------------ institutional gates
def _gates(**over):
    kw = dict(score=80, rr=2.0, regime={"structure": "DIRECTIONAL", "tradeability": 70},
              risk_approved=True, effective_risk=0.5, consensus=0.8,
              ensemble={"approved": True, "ensembleScore": 70}, learning_action=None,
              symbol_loss_streak=0, core_directions={"smc": "LONG", "mtf": "LONG"},
              signal_direction="LONG")
    kw.update(over)
    return institutional_gates(**kw)


def test_clean_signal_is_approved():
    g = _gates()
    assert g["approved"] and g["status"] == "APPROVED" and g["failures"] == []


@pytest.mark.parametrize("over,needle", [
    ({"score": 70}, "score 70 < 75"),
    ({"rr": 1.2}, "rr 1.20 < 1.5"),
    ({"regime": {"structure": "DIRECTIONAL", "tradeability": 40}}, "tradeability"),
    ({"regime": {"structure": "CHOP", "tradeability": 70}}, "CHOP"),
    ({"risk_approved": False}, "risk evaluation rejected"),
    ({"effective_risk": 2.5}, "effective risk"),
    ({"core_directions": {"smc": "SHORT"}}, "core agent smc opposes"),
    ({"consensus": 0.4}, "agent consensus"),
    ({"ensemble": {"approved": False}}, "ensemble gate rejected"),
    ({"ensemble": {"approved": True, "ensembleScore": 50}}, "ensemble score < 55"),
    ({"learning_action": "BLOCK"}, "adaptive learning"),
    ({"symbol_loss_streak": 3}, "loss streak"),
])
def test_each_gate_rejects_with_its_reason(over, needle):
    g = _gates(**over)
    assert not g["approved"] and g["status"] == "REJECTED"
    assert any(needle in f for f in g["failures"]), g["failures"]


def test_directional_signal_without_a_usable_rr_is_rejected():
    for missing in (0, None):
        g = _gates(rr=missing)
        assert not g["approved"]
        assert any("no risk/reward" in f for f in g["failures"])


def test_wait_without_rr_does_not_pile_on_a_misleading_failure():
    g = _gates(rr=0, signal_direction="WAIT", core_directions={})
    assert not any("risk/reward" in f for f in g["failures"])


def test_a_wait_core_agent_does_not_count_as_opposing():
    assert _gates(core_directions={"smc": "WAIT", "mtf": "LONG"})["approved"]


# ------------------------------------------------------------------ strategy selector
def test_strategy_profiles_and_bounds():
    base = {"structure": "DIRECTIONAL", "volatility": "NORMAL", "trend": "BULL_TREND", "tradeability": 50}
    aligned = select_strategy(base, "LONG")
    assert aligned["profile"] == "TREND_CONTINUATION" and aligned["confidenceMultiplier"] == 1.134
    assert select_strategy(base, "SHORT")["confidenceMultiplier"] == 0.972  # counter-trend is penalised
    chop = select_strategy({"structure": "CHOP", "volatility": "NORMAL", "tradeability": 50}, "LONG")
    assert chop["profile"] == "DEFENSIVE_SELECTIVE" and chop["minScoreFloor"] == 82.0
    assert select_strategy({"structure": "RANGE", "volatility": "EXPANSION", "tradeability": 50}, "LONG")["minScoreFloor"] == 80
    for tradeability in (0, 100):
        m = select_strategy({**base, "tradeability": tradeability}, "LONG")["confidenceMultiplier"]
        assert 0.5 <= m <= 1.3


# ------------------------------------------------------------------ gold desk
def _hour(monkeypatch, h):
    monkeypatch.setattr("engines.pipeline.time.gmtime", lambda: SimpleNamespace(tm_hour=h))


def _gold(**over):
    kw = dict(consec_loss=0, trades_today=0, trades_last_hour=0, swarm_consensus=0.9, rr=2.0)
    kw.update(over)
    return evaluate_gold_desk("XAUUSD", "LONG", 80, **kw)


def test_non_gold_symbols_are_untouched(monkeypatch):
    out = evaluate_gold_desk("EURUSD", "LONG", 10, consec_loss=9, trades_today=99)
    assert out == {"applies": False, "softBlock": False, "hardBlock": False, "sizeMult": 1.0, "blockReasons": []}


def test_gold_peak_clean_trade_is_full_size(monkeypatch):
    _hour(monkeypatch, 14)
    out = _gold()
    assert out["applies"] and not out["softBlock"] and not out["hardBlock"]
    assert out["sizeMult"] == 1.0 and out["blockReasons"] == []


def test_gold_off_peak_only_shrinks_size(monkeypatch):
    _hour(monkeypatch, 3)
    out = _gold()
    assert out["sizeMult"] == 0.7 and not out["softBlock"] and out["blockReasons"] == []


@pytest.mark.parametrize("over,soft,hard,reason", [
    ({"swarm_consensus": 0.5}, True, False, "weak swarm consensus"),
    ({"consec_loss": 2}, True, False, "consecutive losses"),
    ({"consec_loss": 4}, False, True, "consecutive loss halt"),
    ({"trades_today": 12}, False, True, "daily trade cap"),
    ({"trades_last_hour": 4}, False, True, "overtrading"),
])
def test_gold_blocks_carry_their_reason(monkeypatch, over, soft, hard, reason):
    _hour(monkeypatch, 14)
    out = _gold(**over)
    assert out["softBlock"] is soft and out["hardBlock"] is hard
    assert any(reason in r for r in out["blockReasons"]), out["blockReasons"]


def test_gold_low_score_is_a_soft_block_with_reason(monkeypatch):
    _hour(monkeypatch, 14)
    out = evaluate_gold_desk("XAUUSD", "LONG", 60, consec_loss=0, trades_today=0, swarm_consensus=0.9, rr=2.0)
    assert out["softBlock"] and out["blockReasons"] == ["score below 65"]


def test_gold_size_never_drops_below_the_floor(monkeypatch):
    _hour(monkeypatch, 3)
    out = evaluate_gold_desk("XAUUSD", "SHORT", 50, consec_loss=2, trades_today=9, swarm_consensus=0.1, rr=1.0)
    assert out["sizeMult"] == 0.2


# ------------------------------------------------------------------ intermarket
def _prices(first, last):
    return deque([first, (first + last) / 2, last], maxlen=10)


UP, DOWN, FLAT = _prices(100, 101), _prices(100, 99), _prices(100, 100.01)


@pytest.mark.parametrize("symbol,direction,dxy,confirmed", [
    ("EURUSD", "LONG", DOWN, True),     # weaker dollar supports EURUSD long
    ("EURUSD", "LONG", UP, False),
    ("EURUSD", "SHORT", UP, True),
    ("EURUSD", "SHORT", DOWN, False),
    ("USDJPY", "LONG", UP, True),       # USD is the base: moves with the dollar
    ("USDJPY", "SHORT", UP, False),
    ("XAUUSD", "LONG", DOWN, True),     # gold trades against the dollar
    ("XAUUSD", "SHORT", UP, True),
])
def test_dxy_confirmation_follows_the_dollar_leg(symbol, direction, dxy, confirmed):
    out = intermarket_check(symbol, direction, dxy, deque())
    assert out["available"] and out["confirmed"] is confirmed


def test_intermarket_says_unknown_instead_of_guessing():
    assert intermarket_check("EURUSD", "LONG", FLAT, deque())["confirmed"] is None           # dollar flat
    assert intermarket_check("EURUSD", "LONG", deque([100, 101]), deque())["available"] is False  # too few ticks
    assert intermarket_check("ETHBTC", "LONG", UP, deque())["available"] is False             # no USD leg
    assert intermarket_check("EURUSD", "WAIT", UP, deque())["available"] is False


# ------------------------------------------------------------------ the verdict explains itself
def test_gold_only_block_is_explained():
    gates = {"approved": True, "failures": []}
    gold = {"softBlock": True, "hardBlock": False, "blockReasons": ["weak swarm consensus"], "notes": ["off-peak session"]}
    r = wait_reasons(pipeline_reasons=[], gates=gates, gold=gold, directional=True)
    assert r == ["gold desk: weak swarm consensus"]  # size notes are not block reasons


def test_wait_reasons_are_never_empty():
    quiet = {"softBlock": False, "hardBlock": False, "blockReasons": []}
    assert wait_reasons(pipeline_reasons=[], gates={"failures": []}, gold=quiet, directional=False) == ["no directional consensus"]
    assert "no reason was recorded" in wait_reasons(pipeline_reasons=None, gates={}, gold=quiet, directional=True)[0]


def test_pipeline_and_gate_reasons_come_through_in_order():
    r = wait_reasons(pipeline_reasons=["stale price"], gates={"failures": ["score 60 < 75"]},
                     gold={"softBlock": False, "hardBlock": False}, directional=True)
    assert r == ["stale price", "score 60 < 75"]
