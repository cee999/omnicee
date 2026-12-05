"""Bayesian posterior and the ensemble gate."""

from __future__ import annotations

import hashlib
import itertools
import json

import pytest

from ensemble.validation import LAYER_WEIGHTS, LR_FACTORS, bayesian_posterior, ensemble_gate

STRONG = {"agentAgreement": 0.9, "score": 90, "tradeability": 80, "rr": 3.5}
WEAK = {"agentAgreement": 0.4, "score": 60, "tradeability": 40, "rr": 1.0}


@pytest.mark.parametrize("features,posterior,approved,penalty,n", [
    (STRONG, 0.9689, True, 0, 4),
    ({"agentAgreement": 0.7, "score": 80, "tradeability": 60, "rr": 2.5}, 0.7803, True, 0, 4),
    (WEAK, 0.0627, False, 15, 4),
    ({**STRONG, "riskRejected": True}, 0.8539, True, 0, 5),
    ({}, 0.1266, False, 15, 3),                       # no evidence: weak defaults, and no R:R factor
])
def test_known_posteriors(features, posterior, approved, penalty, n):
    out = bayesian_posterior(features)
    assert (out["posterior"], out["approved"], out["penalty"], out["evidenceCount"]) == (posterior, approved, penalty, n)


def test_every_factor_comes_from_the_table_and_is_signed_correctly():
    out = bayesian_posterior({**STRONG, "riskRejected": True})
    names = {f["name"] for f in out["topFactors"]}
    assert names <= set(LR_FACTORS)
    for f in out["topFactors"]:
        p_win, p_lose = LR_FACTORS[f["name"]]
        assert f["direction"] == ("SUPPORTS" if p_win > p_lose else "OPPOSES")


def test_the_whole_decision_surface_is_pinned():
    rows = []
    for ag, sc, tr, rr, rej in itertools.product((0.9, 0.7, 0.4), (90, 80, 60), (80, 60, 40), (3.5, 2.5, 1.7, 1.0, 0), (False, True)):
        o = bayesian_posterior({"agentAgreement": ag, "score": sc, "tradeability": tr, "rr": rr, "riskRejected": rej})
        rows.append([ag, sc, tr, rr, rej, o["posterior"], o["approved"], o["penalty"], o["evidenceCount"],
                     [f["name"] for f in o["topFactors"]]])
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    assert digest == "3fe73dc0a62b43c87d5cd170dff3c92847940b87dc52848d0f876738db9418dd"


def test_better_evidence_never_lowers_the_posterior():
    base = bayesian_posterior({"agentAgreement": 0.7, "score": 80, "tradeability": 60, "rr": 1.7})["posterior"]
    for better in ({"agentAgreement": 0.9}, {"score": 90}, {"tradeability": 80}, {"rr": 3.5}):
        f = {"agentAgreement": 0.7, "score": 80, "tradeability": 60, "rr": 1.7, **better}
        assert bayesian_posterior(f)["posterior"] >= base


# ------------------------------------------------------------------ ensemble gate
def _layer(approved=True, score=80.0, penalty=0, **kw):
    return {"approved": approved, "score": score, "penalty": penalty, **kw}


def test_all_good_layers_are_approved():
    out = ensemble_gate({"monteCarlo": _layer(), "bayesian": _layer(), "statistical": _layer()}, 80)
    assert out["approved"] and out["hardRejections"] == [] and out["ensembleScore"] == 80.0


@pytest.mark.parametrize("name", ["monteCarlo", "bayesian", "statistical"])
def test_a_heavy_layer_rejecting_vetoes_even_a_high_score(name):
    layers = {"monteCarlo": _layer(), "bayesian": _layer(), "statistical": _layer()}
    layers[name] = _layer(approved=False, score=95)
    out = ensemble_gate(layers, 80)
    assert not out["approved"] and out["hardRejections"] == [name]


def test_a_light_layer_rejecting_only_pulls_the_score():
    out = ensemble_gate({"monteCarlo": _layer(), "session": _layer(approved=False, score=20)}, 80)
    assert out["hardRejections"] == [] and out["approved"]            # weight 5: not a veto


def test_a_layer_that_did_not_run_has_a_third_of_the_weight_and_cannot_veto():
    out = ensemble_gate({"monteCarlo": _layer(score=90), "walkForward": _layer(approved=False, score=10, present=False)}, 80)
    assert out["hardRejections"] == []
    row = next(r for r in out["layers"] if r["name"] == "walkForward")
    assert row["weight"] == pytest.approx(LAYER_WEIGHTS["walkForward"] * 0.3)


def test_low_ensemble_score_is_rejected_and_penalties_are_capped():
    out = ensemble_gate({"monteCarlo": _layer(score=40, penalty=20), "bayesian": _layer(score=40, penalty=20)}, 80)
    assert not out["approved"] and out["hardRejections"] == []
    assert out["totalPenalty"] == 35.0 and out["adjustedScore"] == 45.0


def test_adjusted_score_never_goes_negative():
    assert ensemble_gate({"monteCarlo": _layer(penalty=20), "bayesian": _layer(penalty=20)}, 10)["adjustedScore"] == 0.0


def test_no_layers_is_neutral_not_a_crash():
    assert ensemble_gate({}, 70)["ensembleScore"] == 50.0
