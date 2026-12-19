"""Every configured symbol always gets an answer, and the answer is honest."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from orchestrator.verdict import build_verdict, error_verdict, no_data_verdict
from tests.test_api_v1 import H, ctx, make_key  # noqa: F401  (ctx is a fixture)
from tests.test_learning_loop import _wired_engine


def _doc(**kw):
    base = {"symbol": "XAUUSD", "action": "WAIT", "score": {"final": 58.0},
            "consensus": {"direction": "SHORT", "agreement": 0.42},
            "blockedReasons": ["agents disagree", "outside session"], "timestamp": 1}
    return {**base, **kw}


def test_wait_names_the_lean_the_gap_and_what_is_in_the_way():
    v = build_verdict(_doc(), min_score=75)
    assert (v["status"], v["lean"], v["scoreGap"]) == ("WAIT", "SHORT", 17.0)
    assert v["missing"] == ["agents disagree", "outside session"]
    assert "Leaning SHORT on XAUUSD, not a trade yet" in v["headline"]
    assert "58 of 75" in v["headline"] and "42%" in v["headline"] and "agents disagree" in v["headline"]


def test_a_signal_is_not_dressed_as_a_wait_and_a_wait_not_as_a_signal():
    sig = build_verdict(_doc(action="SHORT", score={"final": 82}, blockedReasons=[]), min_score=75)
    assert sig["status"] == "SIGNAL" and sig["missing"] == [] and sig["headline"].startswith("SHORT signal")
    assert build_verdict(_doc(), min_score=75)["status"] == "WAIT"


def test_a_standing_signal_reads_as_still_live():
    v = build_verdict(_doc(action="LONG"), min_score=75, standing=True)
    assert v["status"] == "LIVE" and "still live" in v["headline"]


def test_no_lean_says_so_and_never_invents_a_direction():
    v = build_verdict(_doc(consensus={"direction": "FLAT"}), min_score=75)
    assert v["lean"] == "NEUTRAL" and v["leanStrength"] == "none" and v["headline"].startswith("No lean on")


def test_missing_figures_are_left_out_not_made_up():
    v = build_verdict(_doc(score={}, consensus={"direction": "LONG"}), min_score=75)
    assert v["score"] is None and v["scoreGap"] is None and v["agreement"] is None
    assert "score unknown" in v["headline"] and "%" not in v["headline"]


def test_no_data_and_error_are_distinct_answers():
    nd, er = no_data_verdict("EURUSD", "no live price"), error_verdict("EURUSD", "boom")
    assert nd["status"] == "NO_DATA" and er["status"] == "ERROR"
    assert "fault, not a WAIT" in er["headline"]


def test_the_engine_gives_every_configured_symbol_an_answer():
    eng = _wired_engine(fresh=True)
    eng.cfg = eng.cfg.model_copy(update={"SYMBOLS": "EURUSD,GBPUSD"})
    asyncio.run(eng._analyze_symbol("EURUSD", []))
    assert eng.verdicts["EURUSD"]["status"] in {"WAIT", "SIGNAL", "LIVE"}
    eng._mark_no_data(["GBPUSD"], "no live price for this symbol")
    assert eng.verdicts["GBPUSD"]["status"] == "NO_DATA"
    assert eng.ranker is not None


def test_the_v1_endpoint_never_omits_a_configured_symbol(ctx):  # noqa: F811
    c, _ = ctx
    key = make_key(c)
    c.app.state.engine = None
    body = c.get("/api/v1/verdicts", headers=H(key)).json()
    assert body["count"] == 3 and {v["symbol"] for v in body["verdicts"]} == {"EURUSD", "GBPUSD", "XAUUSD"}
    assert all(v["status"] == "NO_DATA" and v["headline"] for v in body["verdicts"])
    assert isinstance(c, TestClient)
    assert c.get("/api/v1/verdicts").status_code == 401


def test_a_short_scores_as_high_as_the_same_strength_long():
    """The desk score is conviction, not direction. It used to be 50 + raw*50, so a strong
    SHORT scored ~10 and could never reach the 75 the gates require."""
    from orchestrator.engine import Orchestrator
    assert Orchestrator._score_from_raw(-0.8) == Orchestrator._score_from_raw(0.8) == 90.0
    assert Orchestrator._score_from_raw(0.0) == 50.0
