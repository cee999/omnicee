"""Stored engine documents -> /api/v1 contract. The rule under test: nothing is
invented, and anything wrong with a stored signal is *named*, not hidden."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from contracts.api_v1 import QuoteStatus, Side
from services.v1_mapper import map_quote, map_signal

NOW = 1_800_000_000_000


def doc(**over):
    base = {
        "id": "sig-abc", "symbol": "eurusd", "timeframe": "M15", "action": "LONG",
        "state": "VALIDATED", "score": {"final": 82.4, "grade": "B"}, "confidence": None,
        "regime": "TRENDING",
        "consensus": {"direction": "LONG", "rawScore": 0.41, "agreement": 0.72,
                      "participating": 7, "failed": 1},
        "votes": [{"agent": "smc", "direction": "LONG", "score": 0.5, "weight": 1.2, "ok": True}],
        "entry": {"midPoint": 1.1000}, "stopLoss": {"price": 1.0950, "method": "ATR"},
        "targets": [{"price": 1.1100, "rr": 2.0, "closePct": 50},
                    {"price": 1.1150, "rr": 3.0, "closePct": 50}],
        "reasons": ["BOS on M15", "H1 aligned"], "timestamp": NOW - 5_000,
    }
    base.update(over)
    return base


def test_complete_signal_maps_without_inventing_anything():
    s = map_signal(doc(), NOW)
    assert s is not None
    assert (s.id, s.symbol, s.side, s.state, s.grade) == ("sig-abc", "EURUSD", Side.LONG, "validated", "B")
    assert s.entry == 1.1 and s.stop_loss == 1.095 and [t.price for t in s.targets] == [1.11, 1.115]
    assert s.risk_reward == 2.0            # |1.11-1.10| / |1.10-1.095|
    assert s.confidence is None and s.confidence_basis == "uncalibrated"
    assert s.age_ms == 5_000 and s.data_quality == []
    assert s.consensus and s.consensus.failed == 1 and s.votes[0].agent == "smc"


def test_calibrated_confidence_is_labelled_calibrated():
    s = map_signal(doc(confidence=0.63), NOW)
    assert s and s.confidence == 0.63 and s.confidence_basis == "calibrated"


@pytest.mark.parametrize("action,side", [("BUY", Side.LONG), ("sell", Side.SHORT), ("SHORT", Side.SHORT)])
def test_legacy_action_names_normalise(action, side):
    d = doc(action=action)
    if side is Side.SHORT:
        d.update(entry={"midPoint": 1.1}, stopLoss={"price": 1.105}, targets=[{"price": 1.09}])
    s = map_signal(d, NOW)
    assert s and s.side is side and s.data_quality == []


def test_incoherent_levels_are_withheld_and_flagged_not_repaired():
    s = map_signal(doc(stopLoss={"price": 1.2}), NOW)   # LONG with stop above entry
    assert s is not None
    assert s.entry is None and s.stop_loss is None and s.targets == [] and s.risk_reward is None
    assert s.data_quality == ["levels_incoherent"]


def test_target_on_the_wrong_side_makes_the_whole_set_incoherent():
    s = map_signal(doc(targets=[{"price": 1.11}, {"price": 1.05}]), NOW)
    assert s and s.data_quality == ["levels_incoherent"] and s.targets == []


@pytest.mark.parametrize("field", ["entry", "stopLoss", "targets"])
def test_missing_levels_are_flagged(field):
    d = doc()
    d[field] = None
    s = map_signal(d, NOW)
    assert s and s.data_quality == ["levels_missing"] and s.entry is None


def test_out_of_range_confidence_becomes_null_and_is_flagged():
    s = map_signal(doc(confidence=1.5), NOW)
    assert s and s.confidence is None and "confidence_out_of_range" in s.data_quality


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "82", -5, 500])
def test_unusable_scores_become_null(bad):
    s = map_signal(doc(score={"final": bad, "grade": "Z"}), NOW)
    assert s and s.score is None and s.grade is None


@pytest.mark.parametrize("broken", [
    {"id": ""}, {"id": None}, {"symbol": ""}, {"action": "WAIT"}, {"action": None},
    {"timestamp": None, "createdAt": None},
])
def test_unrepresentable_documents_are_dropped_not_guessed(broken):
    assert map_signal(doc(**broken), NOW) is None


def test_created_at_datetime_fallback():
    when = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
    s = map_signal(doc(timestamp=None, createdAt=when), int(when.timestamp() * 1000) + 1000)
    assert s and s.created_at == int(when.timestamp() * 1000) and s.age_ms == 1000


def test_future_dated_signal_is_flagged_and_age_never_negative():
    s = map_signal(doc(timestamp=NOW + 10 * 60_000), NOW)
    assert s and s.age_ms == 0 and "created_in_future" in s.data_quality


def test_small_clock_skew_is_forgiven():
    s = map_signal(doc(timestamp=NOW + 5_000), NOW)
    assert s and s.data_quality == []


def test_garbage_inside_lists_is_skipped_not_fatal():
    s = map_signal(doc(votes=["x", {"agent": ""}, {"agent": "ok", "score": 9}, None],
                       targets=["x", {"price": "1.11"}, {"price": 1.11}],
                       reasons=[1, "real reason", None]), NOW)
    assert s
    assert [v.agent for v in s.votes] == ["ok"] and s.votes[0].score is None   # 9 is out of range
    assert [t.price for t in s.targets] == [1.11]
    assert s.rationale == ["real reason"]


# ------------------------------------------------------------------ quotes
def q(row, age_limit=90_000):
    return map_quote("EURUSD", row, NOW, age_limit)


def test_fresh_quote_is_live():
    r = q({"price": 1.1, "bid": 1.0999, "ask": 1.1001, "source": "mt5", "atMs": NOW - 2_000})
    assert r.status is QuoteStatus.LIVE and r.age_ms == 2_000 and r.source == "mt5"


def test_old_quote_is_stale_but_keeps_its_price_and_age():
    r = q({"price": 1.1, "atMs": NOW - 120_000})
    assert r.status is QuoteStatus.STALE and r.price == 1.1 and r.age_ms == 120_000


def test_boundary_age_is_still_live():
    assert q({"price": 1.1, "atMs": NOW - 90_000}).status is QuoteStatus.LIVE
    assert q({"price": 1.1, "atMs": NOW - 90_001}).status is QuoteStatus.STALE


def test_unknown_arrival_time_is_never_reported_live():
    r = q({"price": 1.1})
    assert r.status is QuoteStatus.STALE and r.age_ms is None and r.received_at is None


@pytest.mark.parametrize("row", [None, {}, {"price": 0}, {"price": -1}, {"price": float("nan")},
                                 {"price": None}, {"price": "1.1"}])
def test_no_valid_price_is_no_data(row):
    r = q(row)
    assert r.status is QuoteStatus.NO_DATA and r.price is None and r.age_ms is None
